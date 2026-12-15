"""The ADR log's inline markers follow its header (docs/05; #405).

A clause a later ADR makes wrong carries *[superseded by ADR-…]* (or a variant the log
uses: *[superseded in part by ADR-…]*, *[catalog part superseded by ADR-…]*); only a narrowed
**Consequences** line carries *[revised per ADR-…]*. The index by ADR shows an ADR with a
superseded clause as **Partly superseded** (#405, #415). An **Amended by** entry that says a
clause is superseded is matched by a marker citing that entry's ADR in the body (#420).

The requirements specification (docs/03) carries markers too: a requirement an ADR amended or
added carries *[amended by ADR-…]* (or *[added by ADR-…]*). They are append-only like the log's
own (a later amendment adds its marker beside the earlier ones), so every one is pinned in
``REQUIREMENT_MARKERS`` and deleting one fails here (#1203: FR-RESP-1's *[amended by ADR-236]*
could be deleted with every gate green). A new marker is pinned in the change that adds it, and
each cites an ADR the log records.
"""

from __future__ import annotations

import re
from collections import Counter

from tests.conftest import REPO_ROOT

ADR_LOG = REPO_ROOT / "docs" / "05-adr-log.md"
SPEC = REPO_ROOT / "docs" / "03-requirements-spec.md"
REVISED = re.compile(r"\*\[revised per ADR-\d", re.IGNORECASE)
SUPERSEDED = re.compile(r"\*\[[^\]]*?superseded (?:in part )?by ADR-\d", re.IGNORECASE)
HEADING = re.compile(r"^### ADR-(\d{3}) ")
AMENDED_BY = "**Amended by:**"
# One Amended-by entry per later ADR: "ADR-077 — …" or "ADR-070/072 — …".
ENTRY = re.compile(r"ADR-(\d{3})(?:/(\d{3}))? —")
# The ADRs a marker cites: everything between "superseded … by" and the replacement's colon.
CITED = re.compile(r"\*\[[^\]]*?superseded (?:in part )?by (ADR-\d{3}[^:\]]*)", re.IGNORECASE)
INDEX_ROW = re.compile(r"^\| (\d{3}) \| .* \| (Current|Amended|Partly superseded|Superseded) \|")
REQUIREMENT = re.compile(r"^- \*\*((?:FR|NFR)-[A-Z]+-\d+)\b")
# A docs/03 marker and the ADRs it cites (everything before the explanation's colon).
SPEC_MARKER = re.compile(r"\*\[(amended|added) by (ADR-\d{3}[^:\]]*)", re.IGNORECASE)

REQUIREMENT_MARKERS: tuple[tuple[str, str, str], ...] = (
    ("FR-ADMIN-1", "amended", "228"),
    ("FR-CONC-2", "amended", "276"),
    ("FR-DIRECT-2", "amended", "222"),
    ("FR-EXT-16", "amended", "236"),
    ("FR-EXT-16", "amended", "239"),
    ("FR-EXT-16", "amended", "241"),
    ("FR-EXT-16", "amended", "243"),
    ("FR-IMG-14", "amended", "214"),
    ("FR-IMG-14", "amended", "215"),
    ("FR-MEDIA-2", "amended", "186"),
    ("FR-MODEL-13", "amended", "185"),
    ("FR-MODEL-15", "amended", "225"),
    ("FR-MULTI-11", "amended", "216"),
    ("FR-MULTI-11", "amended", "236"),
    ("FR-MULTI-11", "amended", "240"),
    ("FR-MULTI-11", "amended", "258"),
    ("FR-MULTI-11", "amended", "261"),
    ("FR-MULTI-11", "amended", "265"),
    ("FR-MULTI-8", "amended", "216"),
    ("FR-MULTI-9", "amended", "217"),
    ("FR-MULTI-9", "amended", "220"),
    ("FR-REPAIR-2", "amended", "217"),
    ("FR-REPAIR-5", "amended", "223"),
    ("FR-REPAIR-5", "amended", "243"),
    ("FR-RESP-1", "amended", "236"),
    ("FR-SCN-2", "amended", "222"),
    ("FR-SCN-2", "amended", "232"),
    ("FR-SCN-2", "amended", "236"),
    ("FR-STORE-5", "amended", "236"),
    ("FR-VERIFY-11", "amended", "218"),
    ("FR-VERIFY-11", "amended", "220"),
    ("FR-VERIFY-11", "amended", "267"),
    ("FR-VERIFY-11", "amended", "269"),
    ("FR-VERIFY-11", "amended", "272"),
    ("FR-VERIFY-11", "amended", "273"),
    ("FR-VERIFY-11", "amended", "274"),
    ("FR-VERIFY-11", "amended", "275"),
    ("FR-VERIFY-11", "amended", "278"),
    ("FR-VERIFY-16", "added", "255"),
    ("FR-VERIFY-16", "amended", "274"),
    ("FR-VERIFY-8", "amended", "219"),
    ("FR-VERIFY-8", "amended", "222"),
    ("FR-VERIFY-8", "amended", "234"),
    ("NFR-PERF-1", "amended", "190"),
    ("NFR-PERF-2", "amended", "190"),
    ("NFR-PERF-9", "amended", "258"),
    ("NFR-PERF-9", "amended", "261"),
    ("NFR-PERF-9", "amended", "265"),
    ("NFR-REL-1", "amended", "236"),
)
"""Every docs/03 marker as ``(requirement, kind, ADR)``, append-only (#1203). A marker on a
sub-bullet is its requirement's (FR-SCN-2's settings list carries three)."""


def misplaced_revisions(log: str) -> list[int]:
    """The line numbers of *[revised per ADR-…]* markers outside a **Consequences** line."""
    return [
        n
        for n, line in enumerate(log.splitlines(), 1)
        if REVISED.search(line) and not line.startswith("**Consequences:**")
    ]


def superseded_adrs(log: str) -> set[str]:
    """The ADRs whose own text carries a supersession marker (any form: ``SUPERSEDED``)."""
    found: set[str] = set()
    adr: str | None = None
    for line in log.splitlines():
        if heading := HEADING.match(line):
            adr = heading.group(1)
        elif adr is not None and SUPERSEDED.search(line):
            found.add(adr)
    return found


def _adrs(log: str) -> dict[str, list[str]]:
    """Each ADR's lines, heading included."""
    adrs: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in log.splitlines():
        if heading := HEADING.match(line):
            current = adrs.setdefault(heading.group(1), [])
        if current is not None:
            current.append(line)
    return adrs


def amended_superseding(line: str) -> list[set[str]]:
    """The Amended-by entries that say a clause is superseded, each as the ADRs it names."""
    starts = list(ENTRY.finditer(line))
    return [
        {n for n in start.groups() if n}
        for start, end in zip(starts, [*starts[1:], None], strict=True)
        if "superseded" in line[start.end() : end.start() if end else None].lower()
    ]


def unmarked_supersessions(log: str) -> dict[str, list[str]]:
    """The ADRs whose **Amended by** line says a clause is superseded by ADR-NNN while no inline
    marker in the rest of the ADR cites ADR-NNN, with those ADR numbers."""
    found: dict[str, list[str]] = {}
    for adr, lines in _adrs(log).items():
        body = [line for line in lines if not line.startswith(AMENDED_BY)]
        cited = {
            n
            for line in body
            for m in CITED.finditer(line)
            for n in re.findall(r"ADR-(\d{3})", m.group(1))
        }
        for line in lines:
            if line.startswith(AMENDED_BY):
                for entry in amended_superseding(line):
                    if not entry & cited:
                        found.setdefault(adr, []).extend(sorted(entry))
    return found


def standings(log: str) -> dict[str, str]:
    """The index by ADR: each ADR's standing."""
    return {m.group(1): m.group(2) for line in log.splitlines() if (m := INDEX_ROW.match(line))}


def misindexed(log: str) -> dict[str, str | None]:
    """The ADRs with a superseded clause the index by ADR does not show as superseded, with
    the standing it shows instead."""
    index = standings(log)
    return {
        adr: index.get(adr)
        for adr in superseded_adrs(log)
        if index.get(adr) not in {"Partly superseded", "Superseded"}
    }


type Marker = tuple[str | None, str, str]


def requirement_markers(spec: str) -> Counter[Marker]:
    """docs/03's markers as ``(requirement, kind, ADR)``, counted: a marker belongs to the
    requirement whose bullet it is under (``None`` before any, or after a heading)."""
    found: Counter[Marker] = Counter()
    requirement: str | None = None
    for line in spec.splitlines():
        if bullet := REQUIREMENT.match(line):
            requirement = bullet.group(1)
        elif line.startswith("#"):
            requirement = None
        for marker in SPEC_MARKER.finditer(line):
            for adr in re.findall(r"ADR-(\d{3})", marker.group(2)):
                found[(requirement, marker.group(1).lower(), adr)] += 1
    return found


def marker_drift(
    spec: str, pinned: tuple[tuple[str, str, str], ...] = REQUIREMENT_MARKERS
) -> tuple[list[Marker], list[Marker]]:
    """``(deleted, unpinned)``: the pinned markers docs/03 no longer carries, and the markers it
    carries that are not pinned."""
    found = requirement_markers(spec)
    wanted: Counter[Marker] = Counter(pinned)
    return sorted((wanted - found).elements(), key=str), sorted(
        (found - wanted).elements(), key=str
    )


def test_revised_per_marks_only_consequences_lines() -> None:
    assert misplaced_revisions(ADR_LOG.read_text("utf-8")) == []


def test_every_adr_with_a_superseded_clause_is_indexed_as_partly_superseded() -> None:
    log = ADR_LOG.read_text("utf-8")
    assert len(standings(log)) > 150  # the index was read
    assert misindexed(log) == {}


def test_every_amended_by_supersession_has_an_inline_marker() -> None:
    """#420: ADR-001, 017, 023 and 033 said a clause was superseded only on their Amended-by
    line; ADR-009, 022, 048 and 061 already carried the marker."""
    log = ADR_LOG.read_text("utf-8")
    assert {"009", "022", "048", "061"} <= set(_adrs(log))  # the ADRs were read
    assert unmarked_supersessions(log) == {}


def test_the_amended_by_check_flags_what_it_is_for() -> None:
    """Complements on a synthetic log: an Amended-by entry that says "Superseded" (any case) with
    no marker citing its ADR is flagged, even when another entry's ADR is cited or a marker cites
    a different ADR; a marker citing the entry's ADR in any variant (or one of a joint entry's
    ADRs, or alongside another ADR) clears it; an entry that supersedes nothing needs no marker;
    and a marker-shaped quote on the Amended-by line itself does not count."""
    log = "\n".join(
        [
            "### ADR-001 — One",
            "**Amended by:** ADR-002 — X is Superseded by Y; ADR-003 — Z is narrowed",
            "**Decision:** Do X. *[superseded by ADR-009: something else]*",
            "### ADR-004 — Four",
            "**Amended by:** ADR-005 — the W clause is superseded; ADR-006/007 — V is superseded",
            "**Decision:** Do W *[W part superseded in part by ADR-005: W later]*; do V "
            "*[superseded by ADR-001 and ADR-007: V less]*.",
            "### ADR-008 — Eight",
            "**Amended by:** ADR-010 — U is superseded *[superseded by ADR-010: quoted]*",
            "**Decision:** Do U.",
            "### ADR-011 — Eleven",
            "**Amended by:** ADR-012 — T is superseded; ADR-013 — S is superseded",
            "**Decision:** Do T *[superseded by ADR-012: T twice]*; "
            "do S *[superseded by ADR-014: S]*.",
        ]
    )
    assert amended_superseding(log.splitlines()[4]) == [{"005"}, {"006", "007"}]
    assert unmarked_supersessions(log) == {"001": ["002"], "008": ["010"], "011": ["013"]}


def test_the_checks_flag_what_they_are_for() -> None:
    """Complements on a synthetic log: a Decision line marked *[revised per]* (in any case) is
    flagged, a Consequences line is not, and the header's own wording (no ADR number) is not;
    an ADR with a superseded clause, in the plain form or a variant, indexed Amended is
    misindexed, and one indexed Partly superseded is not."""
    log = "\n".join(
        [
            "Narrowed lines are marked *[revised per ADR-…]*.",
            "### ADR-001 — One",
            "**Decision:** Do X. *[revised per ADR-002: X only on Mondays]*",
            "**Consequences:** Y. *[revised per ADR-002: Y on Mondays]*",
            "### ADR-002 — Two",
            "**Decision:** Do Z. *[superseded by ADR-003: Z twice]*",
            "### ADR-003 — Three",
            "**Decision:** Do W. *[Timing superseded in part by ADR-004: W later]*",
            "**Decision:** Do V. *[Revised per ADR-004: V less]*",
            "### ADR-004 — Four",
            "**Decision:** Do U. *[catalog part superseded by ADR-005: U for stories]*",
            "| 002 | Two | Amended | 003 |",
            "| 003 | Three | Amended | 004 |",
            "| 004 | Four | Partly superseded | 005 |",
        ]
    )
    assert misplaced_revisions(log) == [3, 9]
    assert superseded_adrs(log) == {"002", "003", "004"}
    assert misindexed(log) == {"002": "Amended", "003": "Amended"}


def test_every_requirement_marker_is_kept() -> None:
    """#1203: docs/03's amendment markers are append-only: none pinned is deleted, and a new one
    is pinned in ``REQUIREMENT_MARKERS`` in the change that adds it."""
    deleted, unpinned = marker_drift(SPEC.read_text("utf-8"))
    assert deleted == [], f"docs/03 markers are append-only; restore {deleted}"
    assert unpinned == [], f"pin the new docs/03 markers in REQUIREMENT_MARKERS: {unpinned}"


def test_every_requirement_marker_cites_a_recorded_adr() -> None:
    recorded = set(_adrs(ADR_LOG.read_text("utf-8")))
    assert len(recorded) > 250  # the log was read
    cited = {adr for _, _, adr in requirement_markers(SPEC.read_text("utf-8"))}
    assert cited, "no docs/03 marker was read"
    assert cited - recorded == set()


def test_the_requirement_marker_check_flags_what_it_is_for() -> None:
    """Complements on a synthetic spec: deleting a pinned marker (one of two citing the same ADR
    on one requirement too) is flagged as deleted, an unpinned marker as unpinned; a marker on a
    sub-bullet counts as its requirement's, an *[added by]* marker like an amendment; a heading
    ends the requirement, and the explanation after the colon cites nothing."""
    spec = "\n".join(
        [
            "## 1. One",
            "- **FR-ONE-1 (M).** Do X. *[amended by ADR-236: X progressively]*",
            "  - **Detail:** `y` *[amended by ADR-222]*, `z` *[amended by ADR-222]*",
            "- **FR-ONE-2 (S).** Do W. *[added by ADR-255: unlike ADR-001]*",
            "## 2. Two",
            "Prose *[amended by ADR-240]*.",
        ]
    )
    assert requirement_markers(spec) == Counter(
        {
            ("FR-ONE-1", "amended", "236"): 1,
            ("FR-ONE-1", "amended", "222"): 2,
            ("FR-ONE-2", "added", "255"): 1,
            (None, "amended", "240"): 1,
        }
    )
    pinned = (
        ("FR-ONE-1", "amended", "236"),
        ("FR-ONE-1", "amended", "222"),
        ("FR-ONE-1", "amended", "222"),
        ("FR-ONE-2", "added", "255"),
    )
    assert marker_drift(spec, pinned) == ([], [(None, "amended", "240")])
    gone = spec.replace(" *[amended by ADR-236: X progressively]*", "")
    gone = gone.replace(", `z` *[amended by ADR-222]*", ", `z`")
    assert marker_drift(gone, pinned)[0] == [
        ("FR-ONE-1", "amended", "222"),
        ("FR-ONE-1", "amended", "236"),
    ]
