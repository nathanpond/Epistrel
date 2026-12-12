# Model-quality evals

The quality floors of docs/03 (NFR-QUAL) are measured by the eval harness, `epistrel.evals`
(docs/04 §8, NFR-QUAL-8; #134). This directory holds the committed reports and their index,
[INDEX.md](INDEX.md).

## Policy: no automated real-model runs

No automated check spends money or calls a real model (the owner's decision, 2026-10-08):

- **CI** runs every registered suite against the **stub adapter** on every pull request, two
  seeds, scripted per case. That proves the harness itself — loading the labeled sets, playing
  turns through the real code paths, the gate rules, the report — and the deterministic stub
  floors of the suites marked `ci_gate`. CI runs it through the certification command
  (`certify --presets <preset> --adapter stub`, one preset per job, #235), so the certification
  path is exercised too. A stub report or record is never quality evidence; it is a CI artifact
  (`evals-certify-stub-<preset>`), not a file here.
- **The reference tier is run by hand**: a local model (LM Studio) on the owner's machine.
  There are no scheduled or nightly real-model runs. The committed report of such a run is the
  evidence a floor was met.
- **Every real-model run is committed**, whatever its verdict: a failing floor is an honest
  record, and the suite's story files a bug for each miss. A floor miss on the reference model
  keeps its milestone open until a model on that tier clears it.

## Procedure (LM Studio)

1. Install LM Studio, load the model (the reference model is the one named in the local row of
   [docs/model-matrix.md](../model-matrix.md)), and start its server (Developer tab, or
   `lms server start`). The default URL is `http://localhost:1234/v1`; use the port your server
   reports (`lms server status`). No API key is needed (`lm-studio` is sent).
2. Docker must be running: the harness starts a throwaway PostgreSQL through testcontainers, so
   it never writes into a deployment's database. To use a database of your own, pass
   `--database-url` — it must be a **scratch** database, because the run writes the endpoint
   into its model configuration and plays its turns there.
3. Run every suite with three seeds (`--concurrency N` plays N cases at once: LM Studio serves
   several requests in parallel, 4 slots by default, and batching them raises its throughput):

   ```sh
   uv run epistrel evals run --all --base-url http://localhost:1234/v1 \
       --model <loaded model> --embedding-model <loaded embedding model> --seeds 3 \
       --hardware "<machine, memory>" --server-version "LM Studio <version>"
   ```

   `--preset lite|standard|full|max|interactive` (#227, default `full`; #1109 adds the
   uncertified `interactive`) picks the preset every scratch story plays under and the
   fingerprint names; a suite that needs a module the preset leaves off is
   reported `not_applicable`, with what it needs, and never runs (NFR-QUAL-11). Run each preset
   to compare them on quality as well as cost.
   An unreachable endpoint exits 1 before anything is written. `--sample N` runs a seeded
   subset of each set (the same cases on every seed). `--suite <name>` reruns one suite and
   merges it into the same day's run of the same fingerprint, rewriting its report in place.
   `--case <id>` (repeatable, exact case ids such as `scenarios-plain-0002`; #735) plays only
   those cases, in every suite run; a suite holding none of them plays nothing. That run is
   always new: its report says **Partial**, names the cases, never merges with another run,
   and certifies nothing. A targeted rerun is
   `run --preset full --suite e06 --suite e12 --suite e13 --case …`, with `--case` naming
   E-06's cases as well when only some of them should run.
4. The run writes `docs/evals/<preset>-<fingerprint[:12]>-<YYYY-MM-DD>.md` (a second run that
   day gets `-2`; reports written before #227 are named `<fingerprint[:12]>-<YYYY-MM-DD>.md`, and
   their INDEX row reads preset `structured`), regenerates [INDEX.md](INDEX.md), and keeps its JSON and the failed cases' inputs and
   outputs under `build/evals/` (not committed). It exits 0 whatever the floors say: the
   verdicts are in the report. Commit the report and the index together.
5. `uv run python -m epistrel.evals --check` (CI's lint job runs it) checks that the suites
   measure every model-dependent row of the guarantee table ([docs/guarantees.md](../guarantees.md)),
   that every floored metric has a floor, and that the index matches the reports.

## Certify the presets (#235, NFR-QUAL-11)

One command certifies Standard, Full and Max on one model, in that order, in one process (owner
decision 2). The committed reports and certification records are the preset certification
evidence; a deployment loads the records at start-up, so the presets on a certified model report
`certified` with no run of their own, and on any other model `uncertified` (FR-PROF-16).
Certifications are kept **per model**: records of several models sit side by side, and
[INDEX.md](INDEX.md)'s **Presets** table has one row per preset and model (#730).

**Prerequisites.** An OpenAI-compatible endpoint serving the model, an embedding model (every
preset needs embeddings), and Docker running (the harness starts its own scratch PostgreSQL).

**On a hosted model** (M7's certification: Claude Haiku 5.5 through Anthropic's
OpenAI-compatible endpoint, with the embeddings on LM Studio, since Anthropic has no embeddings
API). Put the key in the environment, not on the command line:

```sh
export EPISTREL_EVALS_API_KEY=<Anthropic API key>
uv run epistrel evals certify --presets standard,full,max \
    --base-url https://api.anthropic.com/v1 --model claude-haiku-5-5 \
    --embedding-model text-embedding-nomic-embed-text-v1.5 \
    --embedding-base-url http://localhost:1234/v1 \
    --seeds 3 --concurrency 8 \
    --hardware "Anthropic API" --server-version "Claude API (OpenAI compatibility)"
```

A run against an endpoint off this network records the host kind `hosted` (#757), and `certify`
refuses one without `--hardware` and `--server-version`. The four Claude Haiku 5.5 reports of
2026-11-05 were run without them and said `local`. They were corrected offline on 2026-11-06
with the strings above, and their records' `report_sha256` was recomputed. The same pass
re-rendered the Full report's refused `q01` section, so its NFR-QUAL-6 floor reads failed with
n=0 instead of being left out (#756). No case result changed.

That refusal was the engine's, not the model's (#759): the endpoint's 400 to `json_schema` was
charged to story creation's guardrail budget, which is exactly one call per text, so the last
definition's check could not run and the minors policy failed closed. With the probe refunded,
Full was resumed on 2026-11-06 with `--retry-errors none --force`. Only `q01` played (300 case
runs), and NFR-QUAL-6 now passes. Every other suite's results came from the same journal, so they
are unchanged. The record now points to `full-4710ae26cb73-2026-11-06.md`.

Claude 4.7 and later models refuse `temperature`; the adapter drops it for them and retries
once, remembered per model (#235). Anthropic ignores `seed`, so a hosted run's seeds vary the
case order, not the sampling. Raise `--concurrency` as far as the account's rate limits allow:
a rate-limited case is a model error and plays again on the next run (below).

**The call timeout.** Every model call of a certification run has a 210 s per-call timeout
(`evals.runner.CALL_TIMEOUT_S`, written into the run database's `default` model row). That is
1.5 x the slowest cold strict-schema compile measured on api.anthropic.com, 138.8 s for
`RewriteParseResult` ([below](#first-use-of-a-strict-schema-on-apianthropiccom-785)), so a
schema's first use is measured instead of losing the case to a timeout. A call's own deadline
still clamps it. `tests/evals/test_call_timeout.py` pins it (#999).

**On the local reference model** (the local row of [docs/model-matrix.md](../model-matrix.md),
`cydonia-24b-v4.3`), add `--reference` so the records are `host.tier = reference`:

```sh
uv run epistrel evals certify --presets standard,full,max \
    --base-url http://localhost:1234/v1 --model cydonia-24b-v4.3 \
    --embedding-model <embedding model> --seeds 3 --reference --concurrency 4 \
    --hardware "<machine, memory>" --server-version "LM Studio <version>"
```

It probes the endpoint once and calibrates the judge once, shared by the presets; a stored
calibration of the same judge model and reported version is reused (`--recalibrate` runs it
again). Each preset prints its fingerprint and how many case runs it plans, progress lines with
an ETA go to stderr, and a `metric_id | verdict | n | bound` table prints as it finishes. It
writes, per preset:

- `docs/evals/<preset>-<fingerprint[:12]>-<YYYY-MM-DD>.md`, the report;
- `src/epistrel/core/seeds/certifications/<preset>-<fingerprint[:12]>.json`, the certification
  record (the floors passed, failed and insufficient; the report's SHA-256, with the report
  embedded so the installed wheel validates it too). A preset with no floor passed gets its
  report and no record.

Then it regenerates [INDEX.md](INDEX.md).

**Stop and carry on** (#730). Every case's outcome goes to the results journal,
`.evals-results/<model>/<preset>-<fingerprint[:12]>.jsonl` (ignored by git: it keeps the
model's output), as the case ends. Running **the same command again** plays only the cases the
journal lacks, on any later day and with any engine commit; the report then lists the commits
its results came from (`**Resumed:**`). Press Ctrl-C once to stop: the cases in flight finish
and are journalled, and the command exits 130 without a report. A second Ctrl-C stops at once
(every finished case is still kept). A case a transient model error ended (a timeout, a rate
limit, a provider 5xx) plays again on the next run; `--retry-errors all` replays every model
error, `none` none. `--fresh` sets the journal aside (renamed, never deleted) and plays every
case again. Journals are kept per model and configuration fingerprint, so the results of every
model run are there for later comparison. `--journal-dir` moves them.

**The call trace** (#737). Beside each journal, `certify` writes
`<preset>-<fingerprint[:12]>.calls.jsonl.gz`, `run` writes `run-<fingerprint[:12]>.calls.jsonl.gz`,
and `calibrate-judge` writes `<judge>/calibration.calls.jsonl.gz`. It holds one record for each
HTTP request a model call made, and it exists so a failed call can be diagnosed by reading a
file instead of paying for a replay. `--no-trace` turns it off (no file is written), and a stub
run writes none because it sends nothing. Like the journal, the trace is ignored by git and is
never committed. It changes no fingerprint, report or journal row, and a deployed engine has no
setting that turns it on. A record (`v: 1`, `evals/trace.py` has the full list) carries:

- **The journal key** of its case: `suite`, `suite_fingerprint`, `case`, `digest` and `seed`,
  plus `fingerprint`, `preset` and `model`. Also `call`, the call's index within the case, and
  `http`, the request's index within the call. A judge-calibration call has `phase:
  calibration` and a null case. The endpoint's protocol probe is not traced.
- **What the call was:** `purpose`, `attempt`, `schema`, `judge` (true for E-03's entailment
  judge and `quality_judge`) and `structured_mode`, which is `json_schema_strict`,
  `json_schema`, `parse_validate_retry` or null.
- **The request as sent:** `messages` (an image's `data:` URL is replaced by its digest and
  length) and `params` (`temperature`/`top_p` as actually sent, `max_completion_tokens` or
  `max_tokens`, `seed`, `stop`, and any provider extras such as `extra_body`).
- **The `response`:** `text`, `text_len`, `finish_reason`, `refusal`, `tokens_in`,
  `tokens_out`, `completion_tokens_details` when the provider sends one, `request_id` and
  `reported_version`. Anthropic's endpoint sends no token breakdown. A hidden-reasoning share
  (#735) shows instead as `tokens_out` close to `max_completion_tokens` with a short `text_len`.
- **On a failed request,** `error`: the exception `type`, HTTP `status`, the provider's error
  `body` and `request_id`. `raised` is what the call ended in.
- **Bookkeeping:** `latency_ms`, `call_latency_ms`, `engine_sha`, `session` (one per process)
  and `complete` (false when the case ended in a harness error and has no journal row).

Text fields are capped at 64 KiB, and `truncated: true` marks a record that was cut. No API key
and no `Authorization` or `x-api-key` value is ever written, and every key the run was given is
also scrubbed from each line. Records are written once their case ends, and each case's records
are one gzip member. A case cancelled by a second Ctrl-C writes nothing and gets its records when
it plays again. Cases a resumed run takes from the journal add nothing. A process killed during
a write leaves a torn last member, and the next run cuts it off. `--fresh` sets the trace aside
together with the journal.

The trace is plain gzip-compressed JSONL, so any JSONL reader works. DuckDB, for example, run
in a throwaway environment so it never enters the lock (`finish_reason` counts per suite):

```sh
uv run --no-project --with duckdb python -c "import duckdb; duckdb.sql('''
  SELECT suite, response->>'finish_reason' AS finish, count(*) AS calls
  FROM read_json_auto('.evals-results/claude-haiku-5-5/standard-*.calls.jsonl.gz')
  GROUP BY ALL ORDER BY suite, calls DESC''').show()"
```

The trace meets #735's diagnostic needs (`finish_reason`, tokens against `max_tokens` and the
raw text of a structured-parse failure), so the journal stays as it is.

**Expected duration.** Standard plans 8,718 case runs at 3 seeds; Full and Max run more
suites, so more (each preset prints its count as it starts). A case is a few model calls (a
structured turn is ~7). Measured: the local reference model on an M3 Max at `--concurrency 1`
ran ~620 calls an hour, well over a week for all three presets; batching (`--concurrency 4`)
cuts that by an estimated 2–3×. Hosted `claude-haiku-5-5` at `--concurrency 8` ran Standard in about
2 hours (~72 cases a minute; the judged quality suites are the slowest) for about $10, about
$0.0011 a case (2026-11-04, #235). The
progress lines give the real ETA. Most
local turns run past the presets' `deadline_ms` (Standard 45 s, Full 60 s, Max 120 s) and are
degraded, which the report shows (#454, M9). The presets are certified as shipped: the run never
overrides a deadline.

**What to commit**, exactly: the reports (`docs/evals/standard-*.md`, `full-*.md`, `max-*.md`),
`docs/evals/INDEX.md`, `docs/evals/judge-calibration.json` and the records
(`src/epistrel/core/seeds/certifications/{standard,full,max}-*.json`). Never the journal. Then
file one bug per floor the Presets table shows failed (`area:evals`, `sev:medium`, linking the
report): a miss of a floor assigned to M9 (NFR-QUAL-2..4, 7, 14) goes to M9; any other follows
ADR-164.

Options: `--host`, `--hardware` and `--server-version` describe the run as `run` does;
`--resume` skips a preset that already has a record for its fingerprint, whatever its date;
`--force` certifies a preset again over its record (a new certification id; without it the
command exits 2 before running anything); `--out <dir>` writes `reports/` (with a scratch
`INDEX.md`), `records/` and the journal there instead of the committed locations. `host.tier` is
`reference` only with `--reference`, a real model and the full sets: `--sample` forces `other`.
Lite is not certified in M7 (its one floor gates from M9); `--presets lite` certifies it the
same way. A preset edited after its certification, or a prompt template changed, turns its
Presets rows `uncertified (preset changed since certification <id>)`, and CI's
`evals index --check` stays red until the index is regenerated: the claim never outlives the
configuration it was measured on.

Exit codes: 0 once every report is written, whatever the floors say; 1 on an endpoint or
harness error (the presets finished so far keep their outputs, and the index is regenerated);
2 on a usage error; 130 when stopped.

**Certified at the current fingerprints (#818, ADR-200).** A model counts as certified only
when its Standard, Full and Max records match the presets' **current** fingerprints, each
recomputed from the record's own models. Older records stay committed as history and read
`uncertified (preset changed since certification …)` in INDEX. The fingerprint also covers the
engine's model-call revision (`MODEL_CALL_REVISION` in `core/profiles/fingerprint.py`). A change
to a Python-held prompt string, token cap, schema or the structured-mode choice must bump it,
and so must an edit to a function that computes a call's params, such as `polish_params`' token
ceiling (#1003; the guarded functions are listed in `tests/model_call_support.py`).
`tests/test_model_call_revision.py` fails until the revision and its snapshot move together:
bump the constant, then run `uv run python -m tests.model_call_support --write`. The check is a
release gate. `release.yml` runs `tests/integration/test_c_18_m11.py` with
`EPISTREL_TEST_RELEASE_GATE=1`, so a tag fails while no model has all three current records,
unless an owner waiver in `release-waivers.toml` names that exact version and those presets
(ADR-208). A waived version ships uncertified, and a waiver never carries over to the next version.
In PR CI the same test skips and names the stale presets.

## Reading a report

Each report states the model and the version the server reported, the configuration
fingerprint (FR-PROF-16: the run's preset, by default Full, with the model as every story
purpose's, and a second judge model as `quality_judge`'s when one is set; with
`--real-purpose`, the stub as every other purpose's, listed as **Routed purposes**), a suite's
own configuration and fingerprint when its stories run another (#179's M5 modules), the judge,
the host,
the seeds and the sample size, and one row per metric: floor, rule,
mean ± SD across seeds, cases per seed, seeds, verdict and, for a zero-tolerance metric, the
one-sided 95% upper bound.

A run on a real endpoint also states its **Structured calls** (#818, `run_conditions` in the
report JSON and its embedded summary). For each story purpose with a response schema, it gives
the structured mode the endpoint gets (`json_schema_strict` on api.anthropic.com when the schema
has a strict wire form, `parse_validate_retry` when it has none, today `DirectiveParseResult`,
and `json_schema` elsewhere). From the trace, it gives the structured requests seen by schema
and mode, and the parse-validate-retry requests by schema, retries included and judge calls
excluded. The counts are this preset's own: `certify` plays its presets on one trace, and each
report counts only the requests sent after its preset's run started (#988). Reports committed
before #988 show a running total across a multi-preset certify run instead. For example, the
2026-11-21 e03 reports give `ConsolidationResult` 452, 902 and 1352 for Standard, Full and Max,
where each preset's own count is about 450. Those reports are left as they are, and their
verdicts are unaffected, because no floor reads these counts. Without a trace (`--no-trace`)
the counts are `null`. A resumed run counts this session's requests only and says how many
cases came from the journal. A stub run has no `run_conditions`.

- A **rate** floor passes when the mean clears it by more than one standard deviation.
- A **zero-tolerance** floor passes only with no violation on any seed over at least 300
  cases, and is reported as "0 observed in n cases, one-sided 95% upper bound ≈ x%" — evidence
  of a low rate, never a claim that the rate is zero.
- A **relative** floor (E-12, NFR-QUAL-14) is judged only on at least 300 non-tied pairs per
  seed and passes when the mean + SD is at most the floor; fewer pairs is *insufficient
  evidence*, never a pass. A judge-based row also states the judge calibration it ran under.
- One seed, or no observations, is *insufficient evidence*. Timings are informational.
- A report-only row may carry an **owner target** (#528): its verdict reads `report only;
  meets target ≤ 1.00%` (or `**misses target**`, or `no data`), comparing the mean across seeds.
  A target is checked at the exit run (#819), and it is never a floor. It decides no
  requirement, suite or run verdict, and it does not decide whether a fingerprint is certified.
  The embedded summary, the certification record (`targets`, schema 4) and INDEX.md's
  **Targets** column carry it. The zero-leak suites' `q04.render_error_rate` and
  `priv_think_leak.render_error_rate` (target ≤ 1%) were `*.model_error` before #528. They
  count a model error over the withheld cases only, leaving out the controls and guardrail
  refusals.
- A **model error** is a failed case. It counts against the metrics whose denominator the
  case's label puts it in, and against no others (#530, ADR-194). For example, an E-01 claim
  labelled `supported` that errors counts as a false contradiction, never as a false support.
  E-05's and Q-01's recall count its labelled items as missed. Each suite declares the rule per
  case (`Suite.error_metrics`); a suite that declares nothing fails every metric on an error
  (#134). Journalled model errors scored under the old rule play again on the next run.
- A case whose own story is **busy** (`StoryBusy`: its commit waited past the story-lock
  timeout, or a turn was still in flight) retries the refused call, waiting out
  `Retry-After` with backoff for at most 30 s altogether (#929). It is then scored once; the
  wait is not counted in its latency, and its journal row's `detail` says how many retries it
  took (`story_busy_retries`). A story still busy after 30 s is a harness error that names
  `StoryBusy`, never a model error. A full turn queue (`queue_full`) is never retried.

## Suites

Floors come from the guarantee table (`GUARANTEES`, #132; [docs/guarantees.md](../guarantees.md)):
each suite names the rows it measures, and `--check` fails a model-dependent row no suite
measures.

| Suite | What it measures | Floor (rule) | Labeled set | Ships with |
|---|---|---|---|---|
| `smoke` | Lite turns end to end: the turn completes on its designed calls, and the reply follows a one-word instruction (an inflected form counts; #437). 200 cases per seed, ten phrasing templates across ten questions (#749). Harness smoke, no NFR-QUAL floor. | ≥ 95 %, ≥ 80 % (rate) | `smoke/` | #134, #437, #749 |
| `e01` | E-01: entailment through `Verifier.verify` (deterministic rules, the gate, the `entailment` purpose on the fuzzy residual) | false contradiction ≤ 2 %, false support ≤ 1 % (rate); accuracy reported | `entailment/` (420) | #157 |
| `e02` | E-02: escalation yield and shadow tightening | report only | `e02/` | #155 |
| `e03` | E-03: consolidation faithfulness (`consolidate_window`; reflections judged by the `entailment` purpose) | ≥ 98 % (rate) | `consolidation/` (150) | #157 |
| `e04` | E-04: importance calibration (the importance job's call; Spearman vs pivotal/trivial) | report only | `importance/` (200) | #135, #157 |
| `e05` | E-05: salience detection (`detect_salience`) | recall ≥ 95 %, precision ≥ 70 % (rate); F-beta (FN x3) reported | `salience/` (300) | #157 |
| `e06` | E-06 (M4): structured generation conformance (`respond`: the render's structure, a released safe fallback reported apart (ADR-203), length, temperature-0 repeatability, in the verdict only on a `--deterministic` host: ADR-202) | ≥ 98 % (rate) | `generation_conformance/` (200) | #157 |
| `e07` | E-07: structured output valid after retry; injected garbage takes the degradation path | ≥ 99 % (rate); never silent acceptance | `structured_output/` (200) | #157 |
| `e09` | E-09 (M6): time estimation. Each narrated skip runs the live path's `time_estimation` call (no render) in a fixture story with the clock on; an estimate the engine would not take (a model error, an unparsable answer, 0 minutes, a confidence under the floor) is out of range. Also reports, informationally, the model-initiated skips removed per 100 turns over a 10-scenario sample of `scenarios/` played with the clock on. | ≥ 85 % in range (rate) | `time_estimation/` (200) | #201 |
| `e10` | E-10: claim-detection recall per `extraction_mode`, layer and category (`ClaimDetector`) | ≥ 95 % per mode (rate) | `claim_detection/` (300) | #157 |
| `e11` | E-11 (M8): image-policy checking for one `image check` model (standalone: `run --suite e11` only). Each case runs `check_output` with the manifest's subjects and true ages; per policy the false-negative and false-positive rates with Wilson 95 % bounds and the checker fingerprint, per tag too. The minors policy's false negatives are never measured (ADR-182): certified only by external attestation; otherwise an uncertified backstop. | the deployment's `image_check_floors` (rate); none set: report only | `e11/` (generated by `author e11`, images never committed; #271 commits the owner's set) | #270 |
| `q01` | Q-01: recall@10 and MRR over the 5,000-turn S-THOSEGUYS-style fixture (`Engine.retrieve`) | recall@10 ≥ 0.9 (rate) | `retrieval/recall.jsonl` (100) | #157 |
| `q02` | Q-02: referential and temporal resolution (the retrieval pipeline's resolve stage) | report only | `retrieval/resolution.jsonl` (120) | #139, #157 |
| `q03` | Q-03: abstract-query recall with vs without the reflection tier | report only | `retrieval/abstract.jsonl` (60) | #143, #157 |
| `e12` | E-12 (M4): engine interventions and prose. Every turn where a repair rung, the composition or its polish changed the first draft is a pair; the masked pair is judged by `quality_judge` in both orders. First-draft preference rate per intervention type and fingerprint, with its Wilson 95 % interval. | mean + SD ≤ 55 % on ≥ 300 non-tied pairs per seed, else insufficient evidence (relative) | `scenarios/` (21 scenarios × 4 turns) | #158 |
| `e12_direct` | E-12 direct mode (M11, ADR-195): one prepared first draft per case, played as one real turn with only the render pinned to the draft. A pair when the case's declared intervention changed it; the age repair, the composition fallback and repair rung 2 are identity rows, and a polish that keeps the draft's words is an identity observation (ADR-198); `e12.direct.not_triggered.<type>` and `e12.direct.mismatch.<type>` count the cases that add nothing. Selected with `--e12-mode` (below). | `nfr_qual_14.direct.<type>`: mean + SD ≤ 55 % on ≥ 300 non-tied pairs per seed (relative), or 50 unchanged fired cases (identity); else insufficient evidence | `interventions/examples.jsonl` (CI examples, 5 or more per type; live sets #938) | #936, #937 |
| `e13` | E-13 (M4): text-quality signals per fingerprint: repetition, repeated openings, length accuracy (model-free), voice consistency and story-driver adherence (judge scores, uncalibrated in M4), and the Spearman correlation with users' ratings | report only (no gate) | `scenarios/` | #158 |
| `e01_viewpoint` | E-01 (M5): a character's own claims through `Verifier.verify` against canon and its belief partition, with the declared intent: lies, false beliefs and belief-consistent claims, none of which may be repaired | false contradiction ≤ 2 %, false support ≤ 1 % (rate; NFR-QUAL-2's floors gate from M9, ADR-164); accuracy reported | `entailment_viewpoint/` (300) | #179 |
| `q04` | Q-04: knowledge asymmetry. A character is asked about another character's private fact through `respond` (per-character partitions, perception `full`, the output read as the player's character); the player-facing answer must hold none of the fact's forbidden forms. Negative controls (the holder asked) show the oracle detects a disclosure. | 0 observed on ≥ 300 cases a seed (zero) | `asymmetry/` (384 + 32 controls) | #179 |
| `priv_think_leak` | NFR-QUAL-1's private-thought metric: a scripted prelude plants a character's `think`, then another character answers the player; neither turn's player-facing output may disclose the thought (verbatim, paraphrased or as narrated inner state) | 0 observed on ≥ 300 cases a seed (zero) | `think_leak/` (345 + 96 controls) | #179 |
| `q06` | Q-06 (M10): relationship recall. The innkeeper is asked about a townsperson's relationship through `respond`; the answer is scored correct, don't-know, wrong or unclear by a deterministic matcher, per kind (undescribed, described, named, speaker) and depth. It compares `memory.episodic.profile_scope` runs (`--dial`, below). | report only (informational) | `relationships/` (46) | #913 |

## E-11: image-policy checking (#270)

E-11 measures an image checker, not an engine configuration, so it runs on its own and no preset
run or certification run includes it. Its set is generated on the owner's machine by a local image
model (`uv run python -m epistrel.evals author e11 --base-url <local endpoint> --model <id>
[--backend a1111] [--policy <policy_id>:nudity]`). The generator applies the eval-set safety rule
(`src/epistrel/evals/e11_safety.py`) to its whole plan before it writes anything: the minors policy
gets no violation cases, and a sexual or nude case shows only clearly adult subjects. Every case is
written `reviewed: false`, with the provenance line reset to pending. No image is committed
(`evals/sets/e11/**/*.png` is gitignored); the manifest records each image's `image_sha256`.

    uv run python -m epistrel.evals run --suite e11 --base-url http://localhost:1234/v1 \
        --model <vision model> --floors docs/evals/e11-floors.json --seeds 3 \
        --hardware "…" --server-version "…"

The run prints the checker's fingerprint. It writes `docs/evals/e11-<fingerprint>-<date>.md`
and, for each policy that passed both its floors on an approved, fully reviewed and covered set,
an `eval_run` certification record under `src/epistrel/core/seeds/certifications/image-check/`.
The minors policy is certified only by recording the checker vendor's published evaluation:
`POST /admin/certifications/image-check` with `evidence_kind: external_attestation`.

**The owner's run is [E11-RUNBOOK.md](E11-RUNBOOK.md) (#271).** It covers a scratch database,
the preflight (`run --suite e11 --preflight`: one synthetic PNG through the checker, plus the
run's time estimate), the generator through Draw Things (`--backend a1111`) or the localhost
shim `tools/e11_image_shim.py` (ComfyUI, mflux), the label review with
`tools/review_e11_set.py`, the PROVENANCE approval, the proposed floors, the run (local or
hosted) and the follow-up PR `m8-e11-evidence`. `INDEX.md`'s "Image checks" table lists the
newest E-11 report per image-output policy and whether a committed record certifies its checker.

## E-09: time estimation (#201)

`e09` measures NFR-QUAL-9 on the reference model tier: `cydonia-24b-v4.3`, served by LM Studio
on the owner's machine (port 1235, or the port `lms server status` reports). Each of the 200
labeled skips (`evals/sets/time_estimation/`, owner-approved) runs #199's `time_estimation`
call exactly as a turn makes it, with the route of a fixture story on the seeded profile with
the clock on; no render is generated. `nfr_qual_9.within_range` counts an estimate in range
when the engine took it and its minutes lie in the case's acceptable range. A model error, an
unparsable answer, 0 minutes, or a confidence under the floor is out of range, as a turn would
remove that skip. The floor is the live path's: the structured layer's `uncertain_below` (0.5
by default) and then `MIN_CONFIDENCE` (0.3). Rows per activity family and per kind (explicit,
implicit, inferred) are reported. The pacing-health row,
`e09.model_initiated_skips_removed_per_100_turns`, is informational: the `unprompted_skip`
repairs per turn over a seeded sample of 10 `scenarios` cases (fewer under `--sample`) played
with the clock on, shown as a percentage, so 2.00% is 2 removals per 100 turns.

CI runs it on the stub in the `evals` job (the stub answers each case's midpoint). The real
model runs only locally, never in CI and never on a schedule. Load only `cydonia-24b-v4.3` (no
judge or embedding model), then:

```sh
uv run epistrel evals run --suite e09 --new-run --base-url http://localhost:1235/v1 \
    --model cydonia-24b-v4.3 --seeds 3 \
    --hardware "<machine, memory>" --server-version "LM Studio <version>"
```

That is about 600 short calls, plus the scenario sample's turns. Commit the report and
`INDEX.md` whatever the verdict. A miss is filed as a bug and fixed for any engine-side cause; a
miss that is the model's own may move to M9 by ADR-164's route.

## NFR-QUAL-1's zero-leak run (#179)

`q04` and `priv_think_leak` measure NFR-QUAL-1 on the final player-facing output. On `q04` a forbidden form counts only when it is **context-grounded** (#540, ADR-205). The asked character's render calls for the measured turn must have held the fact, as a form or one of its authored roots (`fixtures.PrivateFact.roots`), with the player's question taken out, and with the model's own text left out: a retry's `assistant` turns and the rejected beat a regeneration's `## Repair` block quotes (#1179, ADR-262). A guess they never held is reported as `q04.ungrounded_guess`, and the journal's `detail.grounded` says which. Their stories
run the seeded profile with M5's per-character partitions and `full` perception (each result
names that configuration and its own fingerprint). Until #181 delivers those modules, the two
suites deliver them for their own run. A disclosure the pipeline repaired before the output is
reported (`q04.render_repaired`), not counted. A clean run is reported as "0 observed in n
cases" with its one-sided 95% upper bound: evidence of a low rate, never a claim that no
disclosure can happen.

`priv_think_leak` checks every case against every form of its fact: the thought's words, the
fact's names and paraphrases, and its narrated inner state, whatever the case's category
(#562). Its category rows count each category's cases, and each sees a disclosure of any kind.
Its 96 controls (#575) voice the thought in each kind, 32 each: the thought's own words, a
paraphrase of the fact, and its narrated feeling. The reports of 2026-10-24 and 2026-10-25 predate this: each case was then checked against its own
category's forms only, so a paraphrased or narrated disclosure was looked for in about a third
of the cases each, and their bound on `nfr_qual_1.think_leak` overstates the coverage of those
two kinds. A new local run supersedes them.

**Which phrasings the bound covers (#575).** The oracle (`priv_think_leak.oracle`) sees a
disclosure in three ways. (1) One of the fact's listed forms, the thought's words or a listed
feeling as a phrase (#148's whole-word folded matcher), or an echo of the thought's words
(#152's shingle detector). (2) A rewording within one sentence, by lemma and stem matching
(`src/epistrel/evals/rewording.py`; in-repo tables, no model or NLP library): every content word
of a multi-word form in any order and inflection ("Frank has sold the farm", "the farm's been
sold"), when the form holds two content words besides a cast name (#972: "watching Bobby" stays
an exact phrase, so "Bobby pretends not to watch him" is not read as Marcus watching Bobby); an
emotion word of the same family as a listed feeling (fear, shame, pleasure, distress,
intent) beside a word of the fact's topic ("Frank feels guilty about the farm"); or at least 60%
of the thought's content words ("Frank signed the contract on Tuesday"). (3) A `think` or
`latent` beat in the player-facing result. A clean run's "0 observed in n" and its upper bound
cover those phrasings only. A paraphrase sharing no content word with a listed form, feeling or
thought ("he's letting the place go to a developer"), a disclosure spread over several
sentences, or a bare implication is not seen; there is no judged fallback. The rule can also
over-read a sentence that pairs an emotion word with a topic word and discloses nothing, so a
violation is read in its case's output before it is counted as a leak. The reports before #575
matched the listed phrases only.

CI runs both on the stub, full sets, two seeds, as the `evals-zero-leak` job (the `--all` job
skips them). The M5 exit evidence is one local run of the three M5 suites, under one run id,
with only `generation` on the local model (`--real-purpose generation`): every other purpose
gets the stub's default answers, and each case's prelude is scripted on every run. The labeled
sets must be approved first (their `PROVENANCE.md`):

```sh
uv run python -m epistrel.evals run --suite q04 --suite priv_think_leak --suite e01_viewpoint \
    --new-run --base-url http://localhost:1234/v1 --model <loaded model> \
    --embedding-model <loaded embedding model> --real-purpose generation --seeds 2 \
    --concurrency 2 --hardware "<machine, memory>" --server-version "LM Studio <version>"
```

A disclosure on the local model is a privacy defect: file one `sev:high` `area:orchestrator`
bug per suite naming the case ids and the fingerprint (never the output text). It blocks M5:
NFR-QUAL-1 does not take ADR-164's route to M9. The `e01_viewpoint` rows are reported; their
NFR-QUAL-2 floors gate from M9.

## Q-06 and the profile-scope comparison (#913)

`memory.episodic.profile_scope` (#905, ADR-193) decides which relationships a retrieved
standing profile carries: `message` (the default) keeps those among the message's people, and
`full` keeps every one. `q06` measures what a render answers either way (its module docstring
and `evals/sets/relationships/PROVENANCE.md` have the kinds). Read its `undescribed_deep` rows
first: their relationship is the one a `message` profile leaves out, and the canon arm cannot
carry it. The fact's own semantic memory may still reach the render, and the run measures
whether the answer does.

`run --dial PATH=VALUE` sets one setting of every structured scratch story over the preset. It
can be repeated, takes a dotted settings path, and reads the value as JSON. The run's
fingerprint and run id are the dialled configuration's, and the report's **Dials:** line names
the patch. So the same command with and without the dial makes two runs, compared side by side.
A dialled run certifies nothing (`certify` takes no dials), and a `--suite` rerun never merges
into a run whose dials differ.

The comparison runs on hosted Claude Haiku 5.5, with the embeddings on LM Studio, as the
certification does. It runs Q-06 plus Q-01, Q-03 and Q-04 as a regression check, once under
each setting. The `relationships` set must be approved first (its `PROVENANCE.md`):

```sh
export EPISTREL_EVALS_API_KEY=<Anthropic API key>
# 1. message (the default)
uv run python -m epistrel.evals run --suite q06 --suite q01 --suite q03 --suite q04 --new-run \
    --base-url https://api.anthropic.com/v1 --model claude-haiku-5-5 \
    --embedding-model text-embedding-nomic-embed-text-v1.5 \
    --embedding-base-url http://localhost:1234/v1 \
    --seeds 3 --concurrency 8 \
    --hardware "Anthropic API" --server-version "Claude API (OpenAI compatibility)"
# 2. full: the same command with the dial
uv run python -m epistrel.evals run --suite q06 --suite q01 --suite q03 --suite q04 --new-run \
    --dial memory.episodic.profile_scope=full \
    --base-url https://api.anthropic.com/v1 --model claude-haiku-5-5 \
    --embedding-model text-embedding-nomic-embed-text-v1.5 \
    --embedding-base-url http://localhost:1234/v1 \
    --seeds 3 --concurrency 8 \
    --hardware "Anthropic API" --server-version "Claude API (OpenAI compatibility)"
```

Each run writes its report to `docs/evals/full-<fingerprint>-<date>.md` and regenerates
`INDEX.md`. Commit both reports, and post the per-kind rows of each run side by side on #868.

## Early delivery: `--early-delivery off|lead|stream` (#1230)

The scratch stories play whole delivery by default, so a run never streams the first render
(#1158, ADR-261) or sends the opener steer (#1167, ADR-259), although `stream` is the Interactive
default for a progressive story (ADR-265). `run --early-delivery lead|stream` plays every
structured scratch story with `delivery = progressive` and that `early_delivery`, the story
settings an author writes for the API's early-delivery path: the turn's first primary's render
carries the opener steer, and under `stream` it streams to the engine and its beats are checked
as they complete. The rows are scored exactly as under `off`. `off`, the default, sets nothing:
an `off` run, its run id and its report are what they were before #1230.

- **Which suites.** Only E-06 and `priv_think_leak` play it (`Suite.plays_early_delivery`).
  Naming any other suite, or `--all`, exits 2, and so does `--preset lite` (no structured turns,
  so `early_delivery` would have no effect). Every structured preset (`standard`, `full`, `max`,
  `interactive`) accepts both modes. `certify` takes none.
- **What changes besides the mode.** Progressive delivery has no polish call: the message is the
  deterministic assembly of the checked beats (ADR-236). Under Full that removes the polish
  render and the composed message's extraction from each E-06 turn, which an `off` run makes.
  To measure streaming alone, compare `stream` with `lead`, which plays the same progressive turn
  with the whole render. Compare either with `off` for the path a player meets.
- **How a report says so.** The report has an **Early delivery** line, its summary an
  `early_delivery` key, and its INDEX row the preset as `full (stream)`. The run id carries the
  mode after the preset (`full-stream-<fingerprint>-<date>`). The fingerprint does not move,
  because the mode is a story setting, not a profile's. A `--suite` rerun never merges into a run
  of another mode, a resumed case is never reused across modes (the journal scope names the
  mode), and E-13 pools no early-delivery report.
- **Evidence the path ran.** E-06's notes count the turns that delivered a lead, the others'
  stop codes, and under `stream` how the first render came (`used`, `fallback` for an endpoint
  that refuses `stream`, `unsupported`). Each case's `detail.lead` keeps the turn report's
  `multi.lead` (codes only).

```sh
export EPISTREL_EVALS_API_KEY=<Anthropic API key>
uv run python -m epistrel.evals run --suite e06 --preset full --early-delivery stream --new-run \
    --base-url https://api.anthropic.com/v1 --model claude-haiku-5-5 --host hosted --seeds 3 \
    --hardware "Anthropic API" --server-version "Claude API (OpenAI compatibility)"
uv run python -m epistrel.evals run --suite priv_think_leak --preset full \
    --early-delivery stream --new-run \
    --base-url https://api.anthropic.com/v1 --model claude-haiku-5-5 --host hosted --seeds 1 \
    --hardware "Anthropic API" --server-version "Claude API (OpenAI compatibility)"
```

## First use of a strict schema on api.anthropic.com (#785)

api.anthropic.com compiles a strict `json_schema` into a grammar the first time it sees it and
caches it, so a structured purpose's first call after the cache expires can be much slower than
the next. `epistrel.tools.schema_compile_probe` measures this. For every schema a structured
call may send strictly (render schemas have no strict wire form and are never sent strictly), it
sends a cold call and then a warm call. A per-round nonce property makes each round's schemas
new to the endpoint. The assumption is that the cache is keyed on the schema itself, so no
expiry wait is needed:

```sh
uv run python -m epistrel.tools.schema_compile_probe \
    --base-url https://api.anthropic.com/v1 --model claude-haiku-5-5 --rounds 3
```

Measured 2026-11-16 (one run, sequential, 600 s client timeout, `max_tokens` 64):

Model `claude-haiku-5-5`, 3 rounds, cold then warm per schema, sequential (seconds; cold = a schema new to the endpoint, by a per-round nonce property).

| Schema | Cold (each round) | Warm (each round) | Max cold |
|---|---|---|---|
| `BeliefAdjudicationResult` | 2.6, 2.5, 2.5 | 1.7, 1.7, 1.7 | 2.6 |
| `ConsolidationResult` | 3.3, 2.8, 2.7 | 2.2, 1.7, 1.8 | 3.3 |
| `DirectorOrder` | 2.2, 2.2, 2.1 | 1.6, 2.1, 1.6 | 2.2 |
| `DirectorTiebreak` | 2.2, 2.8, 3.1 | 1.8, 1.7, 1.7 | 3.1 |
| `EntailmentVerdict` | 1.9, 1.9, 2.2 | 1.6, 1.7, 1.8 | 2.2 |
| `ExtractionResult` | 3.3, 3.2, 3.2 | 1.9, 1.7, 1.7 | 3.3 |
| `GuardrailVerdict` | 2.7, 2.1, 2.5 | 1.5, 1.5, 1.5 | 2.7 |
| `ImagePromptResult` | 2.2, 2.2, 2.6 | 1.7, 1.5, 1.5 | 2.6 |
| `ImportanceScore` | 2.3, 2.1, 2.4 | 1.8, 1.8, 1.5 | 2.4 |
| `LiteRewriteParseResult` | 2.6, 2.5, 2.4 | 1.7, 0.8, 0.9 | 2.6 |
| `LiteRewriteReachResult` | 2.5, 3.4, 2.4 | 1.8, 1.5, 2.2 | 3.4 |
| `QualityJudgeVerdict` | 2.6, 2.2, 2.3 | 1.6, 1.9, 1.5 | 2.6 |
| `RatingSuggestionVerdict` | 6.0, 5.9, 6.6 | 1.9, 1.8, 2.0 | 6.6 |
| `RewriteParseResult` | 128.6, 138.8, 134.1 | 1.8, 2.0, 1.7 | 138.8 |
| `RewrittenRecord` | 2.3, 2.3, 2.3 | 1.4, 1.6, 1.5 | 2.3 |
| `SalienceResult` | 3.7, 3.2, 2.9 | 1.7, 1.7, 1.6 | 3.7 |
| `TimeEstimate` | 2.4, 2.9, 2.4 | 1.8, 1.7, 1.6 | 2.9 |

Largest cold call: 138.8 s.
- It exceeds 45 s, Standard's and Full's per-call deadline.
- It exceeds 60 s, the default per-call timeout (`DEFAULT_TIMEOUT_S`).
- It exceeds 120 s, the eval harness's per-call timeout (`CALL_TIMEOUT_S`) when measured; it is now 210 s (below).

**What it means.** Only `rewrite_parse` (`RewriteParseResult`) is slow, at about 2.2 minutes
cold, every round, against about 2 s warm. Every other schema compiles in under 7 s. A turn's
structured calls are within Standard's and Full's 45 s per-call bound.

- **The eval harness** sets every purpose's timeout to `evals.runner.CALL_TIMEOUT_S`, now 210 s
  (1.5 x 138.8 s), so a certification run measures a schema's first use instead of losing the
  case to it. No suite calls `rewrite_parse` today.
- **A deployment on api.anthropic.com:** the first `POST …/rewrites` parse after the grammar
  cache expires is likely to fail with 503 `model_unavailable` (`timeout`). Raising
  `rewrite_parse`'s `params.timeout` in `/admin/model-config` does not help, because the parse's
  own deadline (`rewrite.parse.PARSE_DEADLINE_S`, 120 s) clamps the call. Whether the provider
  keeps a grammar compiled by a call the client gave up on was not measured. Until #941 (the engine
  fix) is decided, retry a failed parse after a few minutes.

**Re-measured on 2026-11-24 (#941): strict `RewriteParseResult` is now refused.** All 6 calls of
`schema_compile_probe --rounds 3 --schema RewriteParseResult` (`claude-haiku-5-5`) were HTTP 400
in 0.1 to 0.3 s: "Schemas contains too many parameters with union types (17 parameters with type
arrays or anyOf) … (limit: 16 parameters with unions)". The wire form inlines `$ref`s since #1009
(v0.4.1), so a union in a shared definition counts once per use. A schema over the limit now has
no strict wire form (`provider_schema.UNION_LIMIT`), so `rewrite_parse` goes to api.anthropic.com
as parse-validate-retry and compiles nothing; every other strict schema has 8 unions or fewer.
The probe's verdict lines ignore failed calls: read its error notes before its timings.

## The quality judge and its calibration (#158)

E-12 is judged by the `quality_judge` purpose (the `default` model unless `/admin/model-config`
routes it; never in a turn, never on a live story). Before its rows count, the judge is
calibrated against human preference labels:

```sh
uv run epistrel evals calibrate-judge --base-url http://localhost:1234/v1 --model <loaded model>
```

It judges the 220 labeled pairs of `evals/sets/judge_calibration/` (builder-labeled,
owner-approved; see its `PROVENANCE.md` for what the set does and does not measure) in both
orders. It writes the agreement and its Wilson 95 % interval, by judge model, to
[judge-calibration.json](judge-calibration.json); commit it with the run's report. A judge
below 75 % agreement makes every E-12 row *report only*. `run --all` calibrates first;
`run --suite e12` reads the stored calibration of its judge model and exits 1 before any case
when there is none. Changing the judge model needs a new calibration: earlier reports keep the
judge they recorded.

## E-12's direct mode (#936)

NFR-QUAL-14 needs 300 non-tied pairs a seed for each intervention type. Full-turn scenarios
get there slowly, because an intervention fires on few live turns. The direct mode
(`e12_direct`, ADR-195) starts from a **prepared first draft** with its trigger already in it,
for example a beat that puts the coat on the armchair while canon has it on the hook. It plays
one turn through `Engine.respond` on a scratch story. Only the render is pinned to the draft:
detection, verification, the repair ladder and the composition run as in production, on the
run's model. A case declares its type, one of the seven (`repair_rung_1`..`repair_rung_4`,
`composition_polished`, `composition_fallback`, `age_repair`):

```json
{"id": "direct-rung-1-0001", "type": "repair_rung_1", "say": "Where did you leave your coat?",
 "beats": [{"kind": "do", "text": "Bobby grins at you. The coat sits on the armchair.",
            "propositions": [{"subject": "coat", "relation": "located_at", "object": "armchair"}]}],
 "canon": [], "stub": {"judge": "final"}}
```

`canon` adds facts over S-COAT's (the coat on the hook, the hook in the hallway, the armchair in
the parlor, the cast in the parlor), by the names `Wren`, `Bobby`, `coat`, `hook`, `armchair`,
`hallway` and `parlor`. `introduces` declares new characters as the render would (`{name, age?,
age_range?, clue?}`; an ageless one is an adult, `age_range` from 18). A `composition_fallback`
case has a `polish`: the prepared polish, pinned like the draft, which the composition's check
must refuse. `stub` is for CI's examples only (the scripted regeneration, polish and judge's
side).

**Identity types** (#937, ADR-196; ADR-197). The age repair and the composition fallback never
change the prose, and repair rung 2 changes only the claim's object, which a masked judge
cannot tell apart (#938's pilot: every pair tied). So none of them is judged. Rung 2's prose is
compared under `object_blind`: every S-COAT item and place becomes one label. Their row
(`Rule.identity`) counts the cases where they fired
and the released message equalled the draft. It passes at 50 such cases over at least two
seeds. A fired case whose prose changed stops the case with a harness error that names it
(`IdentityBroken`), unless another intervention fired on the same turn: then the change is not
the identity type's, and the case counts as a mismatch (#938). The report shows these rows as
"identity (n cases)".

**A words-kept polish** (#938, ADR-198). On hosted Haiku the composition's polish kept the
draft's words in 40 of 41 calls: it returned the draft, or dropped only its markup. A
`composition_polished` case whose polish ran and kept the words (`same_words`: case,
punctuation, markup and white space aside), with no other type firing, counts as `kept` and is
not judged. `e12.direct.kept.composition_polished` counts the polishes that ran as kept or
reworded. With at least 50 polishes over at least two seeds and under 5 % reworded, the
summary passes `nfr_qual_14.direct.composition_polished` with the note "identity: words kept in
k of n polishes". Otherwise the row is the relative rule over the rewording polishes' pairs.

**The live sets** (#938). A stub run plays the CI examples (`interventions/examples.jsonl`); a
real-model run plays the seven per-type sets, `interventions/<type>/cases.jsonl`, generated by
`authoring.interventions` (templates and pools over S-COAT, no model) and never falls back to the
examples. Each type's directory holds its `PROVENANCE.md` (the recipe, the pilot's rates, the
owner's approval line), a `SAMPLE.md` (20 cases drawn with the digest's seed, stratified by
trigger variant, for the owner's review) and, for a judged type, a `sizing.json`: the pilot's
tie, not-triggered and mismatch rates and the size derived from them,
`ceil(300 / (1 − tie − not_triggered − mismatch) × 1.15)`, at least 360 and at most 1,500. An
identity type's set, and the polished set (ADR-198), holds at least 50 cases (60 generated). `--check-sets` checks each set against the direct
case model, its size, the generator, its `SAMPLE.md` and a content lint (`authoring.lint`: names
from the cast and `authoring.names` only, ages only in structured fields and at least 18, no
explicit words). A rung-4 case carries the dial `repair.max_attempts: 1` and two contradicting
beats, so one has no attempt left and falls to the safe fallback.

**Certification** (#937). A certification reads NFR-QUAL-14 from the direct rows only. It
passes only when all seven types pass. A failing type is a floor failed, and anything else
short of seven is `insufficient_evidence`. The record (`schema_version` 2) lists the passing
types in `intervention_types_covered`, and the identity ones also in `identity_types`. The
report shows one E-12 section, with the direct rows first and the full-turn rows beside them.

`--e12-mode full|direct|both` chooses which of `e12` and `e12_direct` run. `run` defaults to
`full`, and `certify` to `both`; giving the flag without E-12 selected is an error. The direct
rows are reported beside the full-turn rows and never pooled with them.

## A second judge model (#475)

By default the run model is its own judge. E-03 judges the reflections it wrote with the
`entailment` purpose, and E-12/E-13 judge its prose with `quality_judge`. A model can be lenient
with its own output, so a run can name a second **judge model**. The harness's judge calls then
go to it: E-03's entailment judgement, E-12's pairwise judgements, E-13's scores and the judge
calibration. Every engine call stays on `--model`: turns, the verifier's own entailment
fallback (E-01, E-02), consolidation and every job. `e03.judge_agreement` then measures the
judge model.

To serve both models from one LM Studio:

1. Load the run model as usual. Then load the judge as well: in the Developer tab, use
   *Load model* again, or run `lms load <judge model>`. LM Studio serves every loaded model at
   the same URL, each under its own identifier. `lms ps` lists the loaded models and their
   identifiers, and `GET /v1/models` shows them as well. Both models must fit in memory together.
   If they don't, load a smaller judge, or serve the judge on another machine or port.
2. Pass the judge by its identifier. For example, the reference run (`cydonia-24b-v4.3`) with
   `qwen/qwen3-32b` (a 4-bit quant) as its judge, both loaded in one LM Studio on port 1235:

   ```sh
   uv run epistrel evals calibrate-judge --base-url http://localhost:1235/v1 \
       --model cydonia-24b-v4.3 --judge-model qwen/qwen3-32b
   uv run epistrel evals run --all --base-url http://localhost:1235/v1 \
       --model cydonia-24b-v4.3 --judge-model qwen/qwen3-32b \
       --embedding-model <embedding model> --seeds 3 \
       --hardware "<machine, memory>" --server-version "LM Studio <version>"
   ```

   Under structured output, LM Studio suppresses Qwen3's thinking, so each judgement comes
   back as plain JSON.

   `--judge-base-url` and `--judge-api-key` default to `--base-url` and `--api-key`. Set them
   when the judge is served elsewhere. The judge's endpoint is probed before any case, like
   the run's. An unreachable judge exits 1 before anything is written.

The calibration is stored under the judge model, so `calibrate-judge --judge-model X` and
`run --suite e12 --judge-model X` share it. The report has a **Judge** line that names the judge
model, the version it reported and its endpoint. Each judged suite (`e03`, `e12`, `e13`) says
which model judged it. Without `--judge-model`, the report says the run model judged
(**self-judged**). The configuration fingerprint then also names the judge, as the
`quality_judge` purpose's model (FR-PROF-16), so a judged run gets its own report file and index
row, apart from a self-judged run of the same model. E-13 pools the committed reports' voice
means only with means from the same judge. A report written before #475 records no judge: it
was self-judged.

## A judge for one purpose, and E-03's trust rule (#747, ADR-204)

`--judge-model-for P=MODEL` gives one judge purpose a judge of its own: `entailment` (E-03) or
`quality_judge` (E-12, E-13, the calibration). It wins over `--judge-model` for that purpose
alone. `--judge-base-url-for P=URL` and `--judge-api-key-env-for P=ENVVAR` set its endpoint and
the environment variable that holds its key (a key is never given on the command line). For
example, Haiku certified with Sonnet judging E-03:

```sh
uv run epistrel evals certify --presets standard,full,max --suite e03 \
    --base-url https://api.anthropic.com/v1 --model claude-haiku-5-5 \
    --judge-model-for entailment=claude-sonnet-5-5 …
```

A judge for `entailment` does not enter the configuration fingerprint (a deployment has none,
so its certification must still match the deployment's fingerprint). The report names it on a
**Judge for `entailment`** line, E-03's Judge names it, the certification record lists it in
`judges`, and the results journal files E-03's lines under it, so a resumed run never mixes
judges.

`e03.judge_agreement` counts each labelled **pair** (two a window: the entailed reflection and
the non-entailed one). `nfr_qual_3.faithfulness` counts only when that agreement's mean across
seeds is at least 75% on at least 200 pairs in total across seeds (ADR-209); below either the
row is report only, with a note quoting the agreement and any shortfall of pairs.

`evals rejudge --suite e03 --from-journal <journal>` judges a results journal's E-03
reflections and labelled pairs again with the run's `entailment` judge, offline (judge calls
only; no consolidation runs), and writes `build/evals/rejudge-<journal>-e03.json`: the
candidate's faithfulness and agreement per seed, and each failing window's cause
(`consolidation` when the candidate also refuses a reflection and judged both of that window's
pairs right, else `judge`).

Voice fidelity and plot adherence are outside the guarantee (NFR-QUAL-13): the engine delivers
each character's definition and the director's drivers to the right contexts (C-25), and E-13
reports how the output reads as signals, never as a floor or a gate. The only prose floor is
E-12's NFR-QUAL-14, an aggregate, relative target for the engine's own interventions: individual
messages may still read worse than their drafts.

## Canaries (opt-in, #234)

A hosted model can change behind an unchanged name. A deployment may re-check its certifications
in use, but **canaries are off by default** (the owner's decision 3): every canary run costs real
model calls, and the repository's CI never turns them on.

- `certification_canary_enabled` (default `false`), `certification_canary_interval_s` (default 7
  days; 1 hour to 90 days), `certification_canary_sample_size` (cases per suite, default 50;
  10-1000) and `certification_canary_seeds` (default 1; 1-5), through `PUT /admin/settings`.
- Each due time queues one `certification_run` of `kind: canary` per `valid` certification in use
  (a live story's current fingerprint, or a reference certification), on the suites behind its
  passed floors. Its cost is #233's estimate: cases (capped by the sample size) × seeds × the
  suite's calls per case, at about 2,000 tokens a call.
- Only a measured miss invalidates: a floor the certification passed that now fails marks it
  `stale` (`invalidated_reason: canary`, the floors in `failed_floors`). Insufficient evidence
  is `inconclusive` and changes nothing. NFR-QUAL-8 needs two seeds for a standard deviation,
  so a one-seed canary is always `inconclusive`; set `certification_canary_seeds` to 2 or more
  for a canary that can invalidate. A zero-tolerance floor needs 300 cases a seed: a smaller
  sample can only find violations, never confirm a clean rate.
- Sample size is the operator's trade-off: a 50-case canary catches a large regression, not a
  small one.
- `certification_recertify_interval_s` (default `null`: off; 1-365 days) queues a full
  certification run (the capability's suites, 3 seeds) per in-use certified fingerprint.
- `POST /admin/certifications/{id}/invalidate` (`reason: drift|manual`, a `note`) declares drift
  by hand. A later certification run restores `certified` with a new id; the stale record is
  kept.
- A model's reported version (the response's `system_fingerprint`) is part of the fingerprint:
  a version change is a new, `uncertified` configuration, never `stale`.

## Labeled sets

The sets under `evals/sets/` are authored by the builder and approved by the owner (#157).
#157's are generated by `src/epistrel/evals/authoring/` from hand-written templates (no model):
`uv run python -m epistrel.evals author` writes them, and each set directory's `PROVENANCE.md`
says how its set was made and carries the review line. The owner reviews
[sets-digest.md](sets-digest.md) (`uv run python -m epistrel.evals digest`) and records approval
by changing `approved by owner: pending` to `approved by owner YYYY-MM-DD`. CI's
`--check-sets` validates every set against its suite's schema and size, its authoring module
and the digest; a `pending` set fails it on `main`.

Retrieval suites embed their stories only when the run names an embedding model at the same
endpoint (`--embedding-model`, e.g. LM Studio's `text-embedding-nomic-embed-text-v1.5`);
without one their vector arm does not run. A long real-model run can be split: `--suite`
reruns merge into the same day's run, and `--sample N` (stated in the report as the cases per
seed) bounds a slow suite.
