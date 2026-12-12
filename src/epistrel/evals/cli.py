"""The eval CLI (#134): ``python -m epistrel.evals`` or ``epistrel evals``.

    uv run python -m epistrel.evals run --all --base-url http://localhost:1234/v1 \\
        --model <loaded model> [--api-key lm-studio] [--seeds 3] [--sample N] \\
        [--concurrency 1] [--hardware "Apple M3 Max"] [--server-version "LM Studio 0.4"] \\
        [--database-url postgresql+psycopg://…]
    uv run python -m epistrel.evals run --adapter stub --all --seeds 2 --fail-on-gate
    uv run python -m epistrel.evals run --preset standard …  # #227, #1109: lite|…|interactive
    uv run python -m epistrel.evals run --suite smoke …     # rerun one suite into today's run
    uv run python -m epistrel.evals run --suite e11 --preflight --base-url … --model … \
        --database-url …                                  # #271: one image through the checker
    uv run python -m epistrel.evals index                    # regenerate docs/evals/INDEX.md
    uv run python -m epistrel.evals index --check            # #235: INDEX.md current (lint)
    uv run epistrel evals certify --presets standard,full,max --base-url … --model … \
        --embedding-model … --seeds 3 --reference          # #235: see ``certify_cli``
    uv run python -m epistrel.evals --check                  # suites ↔ guarantees ↔ index
    uv run python -m epistrel.evals --check-sets             # labeled sets (#157), lint job
    uv run python -m epistrel.evals author                   # regenerate #157's sets
    uv run python -m epistrel.evals digest                   # regenerate the review digest
    uv run python -m epistrel.evals calibrate-judge --base-url … --model …  # #158
    uv run python -m epistrel.evals calibrate-judge --adapter stub
    uv run python -m epistrel.evals run --all … --judge-model <second model> \\
        [--judge-base-url …] [--judge-api-key …]          # #475: a second judge model
    uv run python -m epistrel.evals run --suite q04 --suite priv_think_leak \\
        --suite e01_viewpoint --run-id <id> --base-url … --model … \\
        --real-purpose generation --concurrency 2       # #179: NFR-QUAL-1's exit evidence
    uv run python -m epistrel.evals run --suite q06 \
        --dial memory.episodic.profile_scope=full …     # #913: a run-level settings patch
    uv run python -m epistrel.evals run --suite e06 --early-delivery stream …  # #1230

``run`` needs PostgreSQL: ``--database-url`` (a scratch database; the run writes the endpoint
into its model configuration and plays its turns there), else a throwaway one started through
testcontainers (Docker). ``--adapter`` wins over ``EPISTREL_MODEL_ADAPTER`` (default
``openai``). Seeds are ``--seed-base`` + 0..N-1. An unreachable endpoint exits 1 before any
report. Otherwise the run writes its JSON to ``build/evals/<run>.json`` after every suite, then
its Markdown: ``docs/evals/<preset>-<fingerprint[:12]>-<YYYY-MM-DD>.md`` and the regenerated
index for a real model, ``build/evals/stub-report-<preset>.md`` for the stub. It exits 0 whatever
the floors say —
the verdicts are in the report — and 1 on a harness error (a malformed labeled set, a suite
that could not run, a run that touched a story it did not create) or, with ``--fail-on-gate``
(CI's stub run), when a suite marked ``ci_gate`` fails.

A ``--suite`` rerun merges into the run ``--run-id`` names, by default the latest run of the
same fingerprint on the same UTC day, replacing that suite's rows and rewriting the Markdown in
place; ``--all`` (or ``--new-run``) starts a new run, suffixed ``-2``… when the day already has
one. ``--all`` runs every registered suite, after calibrating the quality judge on the same
engine (#158).

``calibrate-judge`` (#158) runs the quality judge over the labeled calibration pairs
(``evals/sets/judge_calibration``) and stores its agreement, with its Wilson 95 % interval, by
judge model: ``docs/evals/judge-calibration.json`` for a real model (commit it with the run's
report), ``build/evals/judge-calibration.json`` for the stub. A ``run --suite e12`` reads the
stored calibration of its judge model and exits 1 before any case when there is none. Below
75 % agreement every judge-based row is ``report_only``. It exits 0 whatever the agreement,
and 1 on an unreachable endpoint or a malformed set.

``--judge-model`` (#475; ``run`` and ``calibrate-judge``) sends the harness's judge calls to a
second model: E-03's entailment judgement, E-12/E-13's ``quality_judge`` and the calibration,
stored under the judge model. ``--judge-base-url`` and ``--judge-api-key`` default to
``--base-url`` and ``--api-key``. Every engine call keeps ``--model``. Without it the run model
judges, and the report says the judged suites were self-judged.

``--dial PATH=VALUE`` (#913; ``run`` only, repeatable) sets one setting of every structured
scratch story over the run's preset: ``PATH`` is a dotted settings path
(``memory.episodic.profile_scope``) and ``VALUE`` is read as JSON, else taken as a string. The
dials form one merge patch, checked against the preset's settings before anything runs (an
unknown path or a bad value exits 2), under each suite's own dials. The run's fingerprint, and
so its run id and file name, is the dialled configuration's, and the report names the dials:
the same command with and without them makes two runs that can be compared, and never one run.
A ``--suite`` rerun refuses to merge into a run whose dials differ, and ``certify`` takes no
dials: a dialled run certifies nothing.

``--early-delivery off|lead|stream`` (#1230; ``run`` only, default ``off``) plays every structured
scratch story with ``delivery = progressive`` and that ``early_delivery`` (``presets``' module
docstring): the API's early-delivery path, with the opener steer and, under ``stream``, the
streamed first render. Only E-06 and ``priv_think_leak`` play it (``Suite.plays_early_delivery``):
naming any other suite, or ``--all``, exits 2, and so does a preset with no structured turns
(``--preset lite``). The mode is not in the fingerprint; it follows the preset in the run id and
file name (``full-stream-<fingerprint[:12]>-<date>``), the report names it, and a ``--suite``
rerun refuses to merge into a run of another mode. ``off`` changes nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from epistrel.core.errors import InvalidRequest
from epistrel.core.settings_schema import EARLY_DELIVERY_OFF
from epistrel.evals import authoring
from epistrel.evals import check as checks
from epistrel.evals import report as reports
from epistrel.evals import sets as labeled_sets
from epistrel.evals.gate import Verdict
from epistrel.evals.journal import default_root
from epistrel.evals.judge_model import JudgeEndpoint
from epistrel.evals.presets import (
    DEFAULT_PRESET,
    EARLY_DELIVERY_MODES,
    PRESET_NAMES,
    PRESETS,
    PresetName,
    early_delivery_refusal,
)
from epistrel.evals.runner import (
    BUILD_DIR,
    DEFAULT_SEED_BASE,
    DEFAULT_SEEDS,
    DEFAULT_SETS_DIR,
    JUDGE_PURPOSES,
    AdapterConfig,
    AdapterName,
    CalibrationMissing,
    EndpointUnavailable,
    calibration_path,
    default_run_id,
    engine_for,
    judge_layers_for,
    judge_preflight,
    preflight,
    routed_purposes,
    run_calibration,
    run_fingerprint,
    run_suites,
    seeds_from,
)
from epistrel.evals.suites import SUITES, MalformedCase, Suite, get_suites
from epistrel.evals.suites.e12_direct import E12_MODES, select_mode
from epistrel.evals.trace import (
    CallTrace,
    TraceFile,
    calibration_trace_path,
    run_trace_path,
)
from epistrel.tools import model_matrix

if TYPE_CHECKING:
    from epistrel.evals.suites.e11_image_policies import Preflight

E11 = "e11"
EX_FAILED = 1
EX_USAGE = 2
API_KEY_ENV = "EPISTREL_EVALS_API_KEY"
"""The environment variable ``--api-key`` defaults to: a hosted model's key need not appear on
the command line (or in the process list)."""


def stub_markdown(preset: str, early_delivery: str | None = None) -> Path:
    """Where a stub run's Markdown goes by default: ``build/evals/stub-report-<preset>.md``
    (#227: CI runs the stub once per preset), ``stub-report-<preset>-<mode>.md`` under an
    early-delivery mode (#1230)."""
    suffix = f"-{early_delivery}" if early_delivery else ""
    return BUILD_DIR / f"stub-report-{preset}{suffix}.md"


def early_delivery_problem(
    mode: str, preset: PresetName, suites: Sequence[Suite], dials: dict[str, Any] | None = None
) -> str | None:
    """Why ``run --early-delivery mode`` cannot run (#1230), or ``None``: the preset plays no
    structured turn (``presets.early_delivery_refusal``), or a chosen suite does not play the
    early-delivery path (``Suite.plays_early_delivery``). ``off`` always runs."""
    if mode == EARLY_DELIVERY_OFF:
        return None
    refusal = early_delivery_refusal(PRESETS[preset], mode, dials)
    if refusal is not None:
        return f"--early-delivery {mode} --preset {preset}: {refusal}"
    others = sorted(s.name for s in suites if not s.plays_early_delivery)
    if others:
        playing = ", ".join(sorted(n for n, s in SUITES.items() if s.plays_early_delivery))
        return (
            f"--early-delivery {mode}: {', '.join(others)} do(es) not play early delivery; "
            f"name only {playing} (a suite that does not would measure whole delivery under "
            "this mode's name)"
        )
    return None


class DialInvalid(ValueError):
    """A ``--dial`` that is not ``PATH=VALUE`` or that the preset's settings refuse (#913)."""


def dial_patch(dials: Sequence[str]) -> dict[str, Any]:
    """``--dial PATH=VALUE`` flags as one settings merge patch (#913): ``PATH`` dotted,
    ``VALUE`` JSON, else the string as written; a later flag for the same path wins."""
    patch: dict[str, Any] = {}
    for dial in dials:
        path, sep, raw = dial.partition("=")
        keys = path.strip().split(".")
        if not sep or not all(k.strip() for k in keys):
            raise DialInvalid(f"--dial {dial!r}: expected PATH=VALUE (a dotted settings path)")
        try:
            value: Any = json.loads(raw)
        except ValueError:
            value = raw
        node = patch
        for key in keys[:-1]:
            child = node.get(key.strip())
            if not isinstance(child, dict):
                child = node[key.strip()] = {}
            node = child
        node[keys[-1].strip()] = value
    return patch


def checked_dials(dials: Sequence[str], preset: str) -> dict[str, Any] | None:
    """The run's dial patch, refused (``DialInvalid``) when ``preset``'s settings with it do not
    validate (an unknown path, a value out of range); ``None`` without dials."""
    if not dials:
        return None
    patch = dial_patch(dials)
    try:
        PRESETS[preset].effective(patch)  # type: ignore[index]
    except (InvalidRequest, ValidationError, ValueError, TypeError) as exc:
        raise DialInvalid(f"--dial: the {preset} preset's settings refuse {patch}: {exc}") from exc
    return patch


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _endpoint_options(command: argparse.ArgumentParser) -> None:
    """The options a model run and a judge calibration share."""
    command.add_argument(
        "--adapter",
        choices=("openai", "stub"),
        help="the model adapter (default: EPISTREL_MODEL_ADAPTER, else openai)",
    )
    command.add_argument("--base-url", help="the OpenAI-compatible endpoint, e.g. LM Studio's /v1")
    command.add_argument("--model", help="the model every purpose uses")
    command.add_argument(
        "--api-key",
        default=os.environ.get(API_KEY_ENV) or "lm-studio",
        help=f"the endpoint's key (default ${API_KEY_ENV} when set, else lm-studio)",
    )
    command.add_argument("--database-url", help="a scratch database (default: a testcontainer)")
    command.add_argument("--sets-dir", type=Path, default=DEFAULT_SETS_DIR, help="labeled sets")
    command.add_argument("--hardware", default="", help="where the model ran, e.g. 'Apple M3 Max'")
    command.add_argument("--server-version", default="", help="the model server and its version")
    command.add_argument("--calibration-file", type=Path, help=argparse.SUPPRESS)
    command.add_argument(
        "--judge-model",
        help="a second model for the harness's judge calls (E-03, E-12, E-13, the calibration); "
        "default: --model judges itself",
    )
    command.add_argument("--judge-base-url", help="the judge model's endpoint (--base-url)")
    command.add_argument("--judge-api-key", help="the judge endpoint's key (--api-key)")
    purposes = ", ".join(JUDGE_PURPOSES)
    command.add_argument(
        "--judge-model-for",
        action="append",
        type=_purpose_value,
        default=[],
        metavar="PURPOSE=MODEL",
        help=f"a judge for one judge purpose alone ({purposes}; repeatable; #747), over "
        "--judge-model for that purpose",
    )
    command.add_argument(
        "--judge-base-url-for",
        action="append",
        type=_purpose_value,
        default=[],
        metavar="PURPOSE=URL",
        help="that purpose's judge endpoint (default --judge-base-url, else --base-url)",
    )
    command.add_argument(
        "--judge-api-key-env-for",
        action="append",
        type=_purpose_value,
        default=[],
        metavar="PURPOSE=ENVVAR",
        help="the environment variable holding that purpose's judge key (default "
        "--judge-api-key, else --api-key); keys are never given on the command line",
    )


def _purpose_value(value: str) -> tuple[str, str]:
    """``PURPOSE=VALUE`` for the ``--judge-*-for`` flags (#747): a judge purpose and its value."""
    purpose, sep, rest = value.partition("=")
    if not sep or not rest:
        raise argparse.ArgumentTypeError(f"expected PURPOSE=VALUE, got {value!r}")
    if purpose not in JUDGE_PURPOSES:
        raise argparse.ArgumentTypeError(
            f"unknown judge purpose {purpose!r}: choose from {', '.join(JUDGE_PURPOSES)}"
        )
    return purpose, rest


def judge_overrides(args: argparse.Namespace) -> tuple[tuple[str, JudgeEndpoint], ...]:
    """The per-purpose judges the ``--judge-*-for`` flags name (#747); ``ValueError`` for a
    purpose named twice, an endpoint or key for a purpose with no model, or a key variable
    that is not set."""
    found: dict[str, dict[str, str]] = {}
    for flag, field_name in (
        ("judge_model_for", "model"),
        ("judge_base_url_for", "base_url"),
        ("judge_api_key_env_for", "key_env"),
    ):
        for purpose, value in getattr(args, flag, None) or ():
            entry = found.setdefault(purpose, {})
            if field_name in entry:
                raise ValueError(f"--{flag.replace('_', '-')} names {purpose} twice")
            entry[field_name] = value
    overrides: list[tuple[str, JudgeEndpoint]] = []
    for purpose in JUDGE_PURPOSES:
        if purpose not in found:
            continue
        entry = found[purpose]
        if "model" not in entry:
            raise ValueError(f"an endpoint or key for {purpose} needs --judge-model-for")
        key: str | None = None
        if "key_env" in entry:
            key = os.environ.get(entry["key_env"])
            if not key:
                raise ValueError(f"{entry['key_env']} (the {purpose} judge's key) is not set")
        base_url = entry.get("base_url") or args.judge_base_url or None
        overrides.append(
            (
                purpose,
                JudgeEndpoint(
                    entry["model"],
                    base_url.rstrip("/") if base_url else None,
                    key or args.judge_api_key,
                ),
            )
        )
    return tuple(overrides)


def _embedding_options(command: argparse.ArgumentParser, *, required: bool = False) -> None:
    """The embedding model and, when it is not at ``--base-url``, its own endpoint (#235)."""
    command.add_argument(
        "--embedding-model",
        help="the embedding model (at --embedding-base-url, else --base-url)"
        + (" (required)" if required else "")
        + ": the retrieval suites embed their stories with it",
    )
    command.add_argument(
        "--embedding-base-url",
        help="the embedding model's endpoint when it is not --base-url (a hosted chat model "
        "with no embeddings API: keep the embeddings on LM Studio)",
    )
    command.add_argument(
        "--embedding-api-key",
        help="the embedding endpoint's key (default --api-key, or lm-studio with "
        "--embedding-base-url)",
    )


def _trace_option(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--no-trace",
        action="store_true",
        help="write no per-call trace (#737; default: .evals-results/<model>/…calls.jsonl.gz)",
    )
    command.add_argument("--trace-dir", type=Path, help=argparse.SUPPRESS)


def _trace(
    args: argparse.Namespace, config: AdapterConfig, path: Callable[[Path], Path]
) -> CallTrace | None:
    """The command's per-call trace (#737, ``evals.trace``): ``None`` with ``--no-trace``, on
    the stub (it sends nothing), or with no repository to put ``.evals-results/`` in."""
    if args.no_trace or config.adapter == "stub":
        return None
    root: Path | None = args.trace_dir
    if root is None:
        from epistrel.evals.certify_cli import repo_root

        found = repo_root()
        if found is None:
            print("note: no repository here: no call trace (pass --trace-dir)", file=sys.stderr)
            return None
        root = default_root(found)
    trace = CallTrace(
        model=config.model_name,
        engine_sha=model_matrix.engine_sha(),
        file=TraceFile(path(root)),
        preset=config.preset,
        secrets=(
            config.api_key,
            config.judge_api_key,
            config.embedding_api_key,
            *(e.api_key for e in config.judges.values() if e.api_key),
        ),
    )
    return trace


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m epistrel.evals",
        description="Model-quality evals: run suites, regenerate the index, check agreement.",
    )
    p.add_argument(
        "--check",
        action="store_true",
        help="check suites, the guarantee table and docs/evals/INDEX.md agree (exit 1 if not)",
    )
    p.add_argument(
        "--check-sets",
        action="store_true",
        help="check the labeled sets: schema, sizes, provenance, authoring, digest (exit 1)",
    )
    sub = p.add_subparsers(dest="command")
    run = sub.add_parser("run", help="run eval suites against a model (or the stub)")
    which = run.add_mutually_exclusive_group(required=True)
    which.add_argument(
        "--suite",
        action="append",
        choices=sorted(SUITES),
        help="a suite to run (repeatable)",
    )
    which.add_argument("--all", action="store_true", help="every registered suite")
    _endpoint_options(run)
    _embedding_options(run)
    run.add_argument(
        "--real-purpose",
        action="append",
        dest="real_purposes",
        metavar="PURPOSE",
        help="a purpose the endpoint serves (repeatable; default every purpose): every other "
        "purpose gets the stub's default answers (#179: generation alone on a local model)",
    )
    run.add_argument(
        "--preset",
        choices=PRESET_NAMES,
        default=DEFAULT_PRESET,
        help="the preset the scratch stories play under and the fingerprint names (default "
        "full); a suite the preset does not enable is reported not_applicable (#227)",
    )
    run.add_argument("--seeds", type=_positive, help=f"seeds (default {DEFAULT_SEEDS}; 3 for e11)")
    run.add_argument(
        "--floors",
        help="e11 only (#270): image_check_floors for this run, a JSON file or inline JSON "
        "({policy_id: {max_fn, max_fp}}; default: the deployment's setting)",
    )
    run.add_argument(
        "--preflight",
        action="store_true",
        help="e11 only (#271): send one synthetic PNG through the image checker, print its "
        "latency and the run's estimated time, and exit (non-zero when no verdict came back)",
    )
    run.add_argument(
        "--dial",
        action="append",
        default=[],
        dest="dials",
        metavar="PATH=VALUE",
        help="set one setting of every structured scratch story over the preset (repeatable; "
        "#913): a dotted settings path and a JSON value, e.g. "
        "memory.episodic.profile_scope=full; the run's fingerprint names the dialled "
        "configuration",
    )
    run.add_argument(
        "--early-delivery",
        choices=EARLY_DELIVERY_MODES,
        default=EARLY_DELIVERY_OFF,
        help="the early-delivery mode the structured scratch stories play (#1230; default off: "
        "whole delivery); lead or stream sets delivery=progressive with it, for e06 and "
        "priv_think_leak only, and names the mode in the run id and report",
    )
    run.add_argument("--seed-base", type=int, default=DEFAULT_SEED_BASE, help="the first seed")
    run.add_argument("--sample", type=_positive, help="a seeded subset of each set's cases")
    run.add_argument(
        "--case",
        action="append",
        default=[],
        dest="cases",
        metavar="ID",
        help="play only this case id (exact, repeatable; #735): a suite holding none of them "
        "plays nothing, and the partial run is new, never merged",
    )
    run.add_argument(
        "--full",
        action="append",
        default=[],
        choices=sorted(SUITES),
        help="a suite that runs its full set despite --sample (repeatable)",
    )
    run.add_argument(
        "--skip",
        action="append",
        default=[],
        choices=sorted(SUITES),
        help="a suite --all leaves out (repeatable; CI runs the zero-leak suites as a job of "
        "their own)",
    )
    run.add_argument(
        "--e12-mode",
        choices=E12_MODES,
        help="E-12's mode (#936): full turns (the default), prepared drafts (direct), or both",
    )
    run.add_argument("--concurrency", type=_positive, default=1, help="cases at once (1)")
    run.add_argument("--run-id", help="the run to write or merge into")
    run.add_argument("--new-run", action="store_true", help="never merge into an earlier run")
    run.add_argument(
        "--host",
        choices=("ci", "local", "hosted"),
        help="the host's kind (default: hosted for an endpoint off this network, else ci "
        "under CI, else local); never a machine name",
    )
    run.add_argument(
        "--deterministic",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="whether the endpoint honours temperature 0 (#939; default: not for an endpoint "
        "off this network, else yes); E-06 counts repeatability only on such a host",
    )
    run.add_argument(
        "--fail-on-gate",
        action="store_true",
        help="exit 1 when a suite marked ci_gate fails (CI's stub run)",
    )
    run.add_argument("--reports-dir", type=Path, default=checks.REPORTS_DIR, help=argparse.SUPPRESS)
    run.add_argument("--json-dir", type=Path, default=BUILD_DIR, help=argparse.SUPPRESS)
    run.add_argument("--markdown", type=Path, help="where the Markdown goes (see the docs)")
    _trace_option(run)
    calibrate = sub.add_parser(
        "calibrate-judge",
        help="calibrate the quality judge on the labeled pairs and store its agreement (#158)",
    )
    _endpoint_options(calibrate)
    _trace_option(calibrate)
    rejudging = sub.add_parser(
        "rejudge",
        help="judge a results journal's E-03 reflections again with another judge, offline "
        "(#747; judge calls only)",
    )
    _endpoint_options(rejudging)
    rejudging.add_argument("--suite", choices=("e03",), default="e03", help="the suite (e03)")
    rejudging.add_argument(
        "--from-journal",
        type=Path,
        required=True,
        help="the results journal (.evals-results/<model>/<preset>-<fingerprint>.jsonl)",
    )
    rejudging.add_argument(
        "--out", type=Path, help="the JSON result (default build/evals/rejudge-<journal>.json)"
    )
    rejudging.add_argument(
        "--concurrency", type=_positive, default=4, help="judge calls at once (4)"
    )
    from epistrel.evals import certify_cli

    certify_cli.add_parser(sub)
    author = sub.add_parser(
        "author",
        help="regenerate #157's labeled sets from their authoring modules; `author e11 …` "
        "generates E-11's image set from a local image model (#270)",
    )
    from epistrel.evals.authoring import e11 as e11_authoring

    e11_authoring.add_arguments(author)
    sub.add_parser("digest", help="regenerate docs/evals/sets-digest.md")
    index = sub.add_parser("index", help="regenerate docs/evals/INDEX.md from the reports")
    index.add_argument(
        "--reports-dir", type=Path, default=checks.REPORTS_DIR, help=argparse.SUPPRESS
    )
    index.add_argument("--records-dir", type=Path, help=argparse.SUPPRESS)
    index.add_argument(
        "--check",
        action="store_true",
        dest="index_check",
        help="regenerate in memory and exit 1 when INDEX.md differs (#235: the lint job)",
    )
    return p


def _adapter(args: argparse.Namespace) -> AdapterName:
    chosen = args.adapter or os.environ.get("EPISTREL_MODEL_ADAPTER") or "openai"
    return "stub" if chosen == "stub" else "openai"


def _run_id(args: argparse.Namespace, base: str) -> tuple[str, Path | None]:
    """The run's id, and the JSON of the run it merges into (``None``: a new run)."""
    json_dir: Path = args.json_dir
    if args.run_id:
        existing = json_dir / f"{args.run_id}.json"
        return args.run_id, existing if existing.is_file() else None
    same_day = sorted(
        (
            p
            for p in json_dir.glob(f"{base}*.json")
            if p.stem == base or p.stem.startswith(f"{base}-")
        ),
        key=lambda p: (len(p.stem), p.stem),
    )
    if args.suite and not args.new_run and not getattr(args, "cases", None) and same_day:
        return same_day[-1].stem, same_day[-1]
    taken = [*json_dir.glob(f"{base}*.json"), *reports.report_files(args.reports_dir)]
    return reports.unique_run_id(base, taken), None


def _config(args: argparse.Namespace, adapter: AdapterName) -> AdapterConfig:
    return AdapterConfig(
        adapter=adapter,
        base_url=args.base_url.rstrip("/") if args.base_url else None,
        model=args.model,
        api_key=args.api_key,
        embedding_model=getattr(args, "embedding_model", None),
        embedding_base_url=(getattr(args, "embedding_base_url", None) or "").rstrip("/") or None,
        embedding_api_key=getattr(args, "embedding_api_key", None),
        database_url=args.database_url,
        hardware=args.hardware,
        server_version=args.server_version,
        host=getattr(args, "host", None),
        deterministic=getattr(args, "deterministic", None),
        judge_model=args.judge_model or None,
        judge_base_url=args.judge_base_url.rstrip("/") if args.judge_base_url else None,
        judge_api_key=args.judge_api_key,
        judge_for=judge_overrides(args),
        real_purposes=tuple(getattr(args, "real_purposes", None) or ()) or None,
        preset=getattr(args, "preset", DEFAULT_PRESET),
        early_delivery=getattr(args, "early_delivery", EARLY_DELIVERY_OFF),
    )


async def _rejudge(args: argparse.Namespace) -> int:
    """``rejudge`` (#747, ``evals.rejudge``): the journal's E-03 reflections judged again."""
    from epistrel.evals import rejudge as rejudging
    from epistrel.evals.suites.e03_consolidation import ConsolidationCase
    from epistrel.orchestrator.models.registry import ENTAILMENT

    adapter = _adapter(args)
    if adapter == "openai" and not (args.base_url and args.model):
        print("error: a real-model rejudge needs --base-url and --model", file=sys.stderr)
        return EX_USAGE
    if not args.from_journal.is_file():
        print(f"error: no journal at {args.from_journal}", file=sys.stderr)
        return EX_USAGE
    config = _config(args, adapter)
    suite = SUITES[args.suite]
    cases = {c.id: c for c in suite.load(args.sets_dir) if isinstance(c, ConsolidationCase)}
    out = args.out or BUILD_DIR / f"rejudge-{args.from_journal.stem}-{args.suite}.json"
    try:
        async with engine_for(config, None) as live, judge_layers_for(config, live) as layers:
            await preflight(live, config)
            layer = layers.get(ENTAILMENT.name, live.models)
            if ENTAILMENT.name in layers:
                await judge_preflight(layer, config, ENTAILMENT.name)
            if adapter == "stub":
                for case in cases.values():
                    suite.script_stub(case, layer.stub)
            found = await rejudging.rejudge(
                layer,
                args.from_journal,
                cases,
                judge_model=config.judge_name_for(ENTAILMENT.name),
                concurrency=args.concurrency,
            )
    except EndpointUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EX_FAILED
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(found.as_json(), indent=2, ensure_ascii=False) + "\n")
    print(rejudging.summary_text(found))
    print(f"wrote {out}")
    return 0


async def _calibrate(args: argparse.Namespace) -> int:
    adapter = _adapter(args)
    if adapter == "openai" and not (args.base_url and args.model):
        print("error: a real-model calibration needs --base-url and --model", file=sys.stderr)
        return EX_USAGE
    config = _config(args, adapter)
    trace = _trace(args, config, lambda root: calibration_trace_path(root, config.judge_name))
    try:
        found = await run_calibration(
            config, sets_dir=args.sets_dir, calibration_file=args.calibration_file, trace=trace
        )
    except EndpointUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EX_FAILED
    except MalformedCase as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EX_FAILED
    ci = f" (95% CI {found.ci95[0]:.2%}-{found.ci95[1]:.2%})" if found.ci95 else ""
    agreement = f"{found.agreement:.2%}" if found.agreement is not None else "-"
    print(
        f"judge {found.judge_model}: agreement {agreement}{ci} on {found.pairs} pairs "
        f"({found.excluded} excluded), floor {found.floor:.0%}: {found.status}; wrote "
        f"{args.calibration_file or calibration_path(config)}"
    )
    return 0


async def _run(args: argparse.Namespace) -> int:
    adapter = _adapter(args)
    if args.suite and E11 in args.suite:
        if len(set(args.suite)) > 1:
            print("error: e11 runs on its own (`run --suite e11`)", file=sys.stderr)
            return EX_USAGE
        if args.dials:
            print("error: --dial is for engine suites; e11 checks images", file=sys.stderr)
            return EX_USAGE
        if args.early_delivery != EARLY_DELIVERY_OFF:
            print(
                "error: --early-delivery is for engine suites; e11 checks images", file=sys.stderr
            )
            return EX_USAGE
        return await _run_e11(args, adapter)
    if args.floors is not None:
        print("error: --floors is e11's (`run --suite e11 --floors …`)", file=sys.stderr)
        return EX_USAGE
    if args.preflight:
        print("error: --preflight is e11's (`run --suite e11 --preflight`)", file=sys.stderr)
        return EX_USAGE
    try:
        chosen = select_mode(
            [s.name for s in get_suites(None if args.all else args.suite)],
            args.e12_mode,
            default="full",
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EX_USAGE
    try:
        dials = checked_dials(args.dials, args.preset)
    except DialInvalid as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EX_USAGE
    problem = early_delivery_problem(
        args.early_delivery,
        args.preset,
        [s for s in get_suites(chosen) if s.name not in args.skip],
        dials,
    )
    if problem is not None:
        print(f"error: {problem}", file=sys.stderr)
        return EX_USAGE
    if args.seeds is None:
        args.seeds = DEFAULT_SEEDS
    if adapter == "openai" and not (args.base_url and args.model):
        print("error: a real-model run needs --base-url and --model", file=sys.stderr)
        return EX_USAGE
    config = _config(args, adapter)
    now = datetime.now(UTC)
    fingerprint_value = run_fingerprint(
        config.model_name,
        dials,
        judge=config.quality_judge_model,
        real_purposes=routed_purposes(config),
        preset=config.preset,
    )
    run_id, merge_from = _run_id(
        args,
        default_run_id(fingerprint_value, now, config.preset, early_delivery=config.early_delivery),
    )
    prior = reports.Report.from_json(_load(merge_from)) if merge_from is not None else None
    if prior is not None and prior.only_cases:
        # #735: a partial run never takes later suites; this one starts its own.
        taken = [*args.json_dir.glob(f"{run_id}*.json"), *reports.report_files(args.reports_dir)]
        run_id, prior = reports.unique_run_id(run_id, taken), None
    if prior is not None and (prior.dials or None) != dials:
        print(
            f"error: run {run_id} ran with dials {prior.dials or 'none'}, this one with "
            f"{dials or 'none'}: a dialled run never merges with another (#913)",
            file=sys.stderr,
        )
        return EX_USAGE
    if prior is not None and (prior.early_delivery or EARLY_DELIVERY_OFF) != config.early_delivery:
        print(
            f"error: run {run_id} played early delivery "
            f"{prior.early_delivery or EARLY_DELIVERY_OFF}, this one "
            f"{config.early_delivery}: a run of one mode never merges with another (#1230)",
            file=sys.stderr,
        )
        return EX_USAGE
    json_path = args.json_dir / f"{run_id}.json"
    failures = args.json_dir / f"{run_id}-failures.jsonl"
    trace = _trace(
        args, config, lambda root: run_trace_path(root, config.model_name, fingerprint_value)
    )
    if trace is not None:
        trace.fingerprint = fingerprint_value

    def merged(report: reports.Report) -> reports.Report:
        if prior is None:
            return report
        combined = prior.model_copy(deep=True)
        for suite in report.suites:
            combined.merge(suite)
        combined.errors = [*prior.errors, *report.errors]
        combined.model_version = report.model_version or prior.model_version
        combined.judge = report.judge or prior.judge
        combined.finished_at = report.finished_at
        combined.verdict = combined.computed_verdict()
        return combined

    def partial(report: reports.Report) -> None:
        reports.write_json(merged(report), json_path)

    try:
        report = await run_suites(
            [s for s in get_suites(chosen) if s.name not in args.skip],
            config,
            seeds_from(args.seeds, args.seed_base),
            sets_dir=args.sets_dir,
            sample=args.sample,
            full=args.full,
            seed_base=args.seed_base,
            concurrency=args.concurrency,
            run_id=run_id,
            failures=failures,
            on_suite=partial,
            now=now,
            calibrate=bool(args.all),
            calibration_file=args.calibration_file,
            dials=dials,
            trace=trace,
            only=args.cases,
        )
    except (EndpointUnavailable, CalibrationMissing) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EX_FAILED
    final = merged(report)
    markdown = _write(args, adapter, final, json_path)
    print(f"wrote {markdown} and {json_path}: run verdict {final.verdict.value}")
    for suite in final.suites:
        print(f"  {suite.name}: {suite.verdict.value}")
    if final.harness_errors:
        print("harness errors:", file=sys.stderr)
        for error in final.harness_errors:
            print(f"  {error}", file=sys.stderr)
        return EX_FAILED
    if args.fail_on_gate and any(s.ci_gate and s.verdict is Verdict.failed for s in final.suites):
        print("a ci_gate suite failed its floors on this run", file=sys.stderr)
        return EX_FAILED
    return 0


def _e11_taken(args: argparse.Namespace) -> list[Path]:
    """The E-11 runs already written (a same-day rerun takes ``-2``…)."""
    return [*Path(args.json_dir).glob("e11-*.json"), *Path(args.reports_dir).glob("e11-*.md")]


async def _run_e11(args: argparse.Namespace, adapter: AdapterName) -> int:
    """``run --suite e11`` (#270; ``suites.e11_image_policies``): configure the image checker
    (``--model`` at ``--base-url``; the stub's ``stub-vision`` on the stub), play the set, write
    the report (``docs/evals/e11-<fingerprint>-<date>.md`` for a real model,
    ``build/evals/e11-stub-report.md`` for the stub) and the records it earned. Exit 2 for
    refused floors, 1 for a set that breaks the rules or a run with harness errors.
    ``--preflight`` (#271) checks one synthetic image instead and exits 1 when no verdict came
    back. A local run records LM Studio's quantization of the checker."""
    from epistrel.evals import e11_safety
    from epistrel.evals.runner import engine_for, host_of
    from epistrel.evals.suites import e11_image_policies as e11
    from epistrel.orchestrator.images import output_check
    from epistrel.orchestrator.models import config as model_config
    from epistrel.orchestrator.models.adapter import ModelParams
    from epistrel.tools.generated import REPO_ROOT

    if adapter == "openai" and not (args.base_url and args.model):
        print("error: a real-model run needs --base-url and --model", file=sys.stderr)
        return EX_USAGE
    try:
        floors = e11.parse_floors(args.floors)
    except (e11.FloorsInvalid, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EX_USAGE
    config = _config(args, adapter)
    now = datetime.now(UTC)
    seeds = seeds_from(args.seeds or e11.DEFAULT_SEEDS, args.seed_base)
    async with engine_for(config, None) as engine:
        if adapter == "openai":
            await model_config.write_config(
                engine.db,
                output_check.PURPOSE,
                keybox=engine.models.keybox,
                principal="system:evals",
                base_url=config.base_url,
                model=config.model,
                api_key=config.api_key,
                # E-11's image checker (its own command): not CALL_TIMEOUT_S (#999).
                params=ModelParams(timeout=120.0),
            )
        else:
            await model_config.write_config(
                engine.db,
                output_check.PURPOSE,
                keybox=engine.models.keybox,
                principal="system:evals",
                model="stub-vision",
            )
        found = await output_check.checker(engine.models, engine.db)
        if found is None:  # pragma: no cover - configured just above
            print("error: no image_check model", file=sys.stderr)
            return EX_FAILED
        print(f"image checker {found.model}: fingerprint {found.fingerprint}")
        if args.preflight:
            return _preflight_result(
                await e11.preflight(engine, config, sets_dir=args.sets_dir, seeds=len(seeds))
            )
        quantization = (
            await e11.lmstudio_quantization(config.base_url, config.model)
            if adapter == "openai" and host_of(config).kind == "local"
            else None
        )
        taken = _e11_taken(args)
        run_id = e11.report_name(found.fingerprint, now, taken)
        try:
            report = await e11.run_e11(
                e11.E11Run(
                    engine=engine,
                    config=config,
                    seeds=seeds,
                    run_id=run_id,
                    sets_dir=args.sets_dir,
                    floors=floors,
                    concurrency=args.concurrency,
                    now=now,
                    quantization=quantization,
                )
            )
        except e11.FloorsInvalid as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EX_USAGE
        except e11_safety.SafetyRefusal as exc:
            print("error: the E-11 set breaks the rules:", file=sys.stderr)
            for problem in exc.problems:
                print(f"  {problem}", file=sys.stderr)
            return EX_FAILED
    markdown = args.markdown or (
        BUILD_DIR / "e11-stub-report.md" if adapter == "stub" else args.reports_dir / f"{run_id}.md"
    )
    json_path = args.json_dir / f"{run_id}.json"
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report.as_json(), indent=2, sort_keys=True) + "\n", "utf-8")
    written, records = e11.write_outputs(report, markdown, repo_root=REPO_ROOT)
    print(f"wrote {written} and {json_path}: verdict {report.verdict}")
    for policy in report.policies:
        print(
            f"  {policy.policy_id}: {policy.verdict}"
            + (f" ({policy.uncertifiable})" if policy.uncertifiable else "")
        )
    for record in records:
        print(f"  record {record}")
    if report.harness_errors:
        for error in report.harness_errors:
            print(f"  {error}", file=sys.stderr)
        return EX_FAILED
    if args.fail_on_gate and report.verdict == Verdict.failed.value:
        return EX_FAILED
    return 0


def _preflight_result(found: Preflight) -> int:
    """Print ``run --suite e11 --preflight``'s outcome."""
    verdicts = ", ".join(f"{k}: {v}" for k, v in sorted(found.verdicts.items())) or "none"
    if not found.ok:
        print(f"preflight failed after {found.latency_s:.1f} s: {found.error}", file=sys.stderr)
        return EX_FAILED
    print(f"preflight passed: a verdict in {found.latency_s:.1f} s ({verdicts})")
    if found.cases:
        print(
            f"estimated run time: {found.cases} cases x {found.seeds} seeds x "
            f"{found.latency_s:.1f} s x 1.2 = {found.estimate_s / 3600:.1f} h"
        )
    else:
        per_check = found.latency_s * 1.2
        print(
            f"no E-11 set yet: about {per_check:.1f} s a check, so 1,000 cases x {found.seeds} "
            f"seeds take about {1000 * found.seeds * per_check / 3600:.1f} h"
        )
    return 0


def _write(
    args: argparse.Namespace, adapter: AdapterName, final: reports.Report, json_path: Path
) -> Path:
    """Write the JSON and the Markdown (and the index, for a real model's report in
    ``docs/evals``); the Markdown's path."""
    reports.write_json(final, json_path)
    if adapter == "stub":
        markdown: Path = args.markdown or stub_markdown(
            final.preset or DEFAULT_PRESET, final.early_delivery
        )
    else:
        markdown = args.markdown or args.reports_dir / f"{final.run_id}.md"
    reports.write_markdown(final, markdown)
    if adapter != "stub" and markdown.parent.resolve() == Path(args.reports_dir).resolve():
        reports.write_index(args.reports_dir)
    return markdown


def _load(path: Path) -> dict[str, object]:
    loaded: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def index_check(reports_dir: Path, records_dir: Path | None = None) -> int:
    """``index --check`` (#235): ``INDEX.md`` byte for byte what the committed reports, the
    committed certification records and the preset constants regenerate; exit 1 when not."""
    expected, _ = reports.index_text(reports_dir, records_dir)
    path = reports_dir / reports.INDEX_NAME
    if not path.is_file() or path.read_text(encoding="utf-8") != expected:
        print(
            f"{path} is stale (a preset, a template or a record changed): run "
            "`uv run python -m epistrel.evals index`",
            file=sys.stderr,
        )
        return EX_FAILED
    print(f"{path} is current")
    return 0


def check() -> int:
    found = checks.problems()
    for problem in found:
        print(problem, file=sys.stderr)
    if found:
        return EX_FAILED
    pending = ", ".join(f"{req} ({story})" for req, story in checks.PENDING.items()) or "none"
    print(f"evals agree with the guarantee table; pending suites: {pending}")
    return 0


def check_sets() -> int:
    found = labeled_sets.problems(DEFAULT_SETS_DIR)
    for problem in found:
        print(problem, file=sys.stderr)
    if found:
        return EX_FAILED
    print(f"labeled sets: {len(labeled_sets.labeled_suites())} suites' sets check out")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command in ("run", "calibrate-judge", "certify", "rejudge"):
        try:
            judge_overrides(args)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EX_USAGE
    if args.check:
        return check()
    if args.check_sets:
        return check_sets()
    if args.command == "author":
        if args.suite == E11:
            from epistrel.evals.authoring import e11 as e11_authoring

            return e11_authoring.main(args)
        for path in authoring.write(DEFAULT_SETS_DIR):
            print(f"wrote {path}")
        return 0
    if args.command == "digest":
        print(f"wrote {labeled_sets.write_digest(DEFAULT_SETS_DIR)}")
        return 0
    if args.command == "run":
        return asyncio.run(_run(args))
    if args.command == "calibrate-judge":
        return asyncio.run(_calibrate(args))
    if args.command == "rejudge":
        return asyncio.run(_rejudge(args))
    if args.command == "certify":
        from epistrel.evals import certify_cli

        return certify_cli.run(args, _adapter(args))
    if args.command == "index":
        if args.index_check:
            return index_check(args.reports_dir, args.records_dir)
        path = reports.write_index(args.reports_dir, args.records_dir)
        print(f"wrote {path}")
        return 0
    parser().print_help(sys.stderr)
    return EX_USAGE


__all__ = ["main", "parser"]
