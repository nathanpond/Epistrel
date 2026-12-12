# Eval report interactive-df1c52b780e9-2026-12-12

<!-- epistrel-eval-report {"date": "2026-12-12", "fingerprint": "sha256:df1c52b780e9f02cd951c14dca806916b38eaae1fea6472a10929c4f037b5aee", "host": "hosted", "judge": null, "judged": [], "judges": {}, "metrics": [{"floor": 0.98, "id": "nfr_qual_7.conformance", "requirement": "NFR-QUAL-7", "sample_size": 200, "value": 0.9983333333333334, "verdict": "pass"}, {"floor": null, "id": "e06.structure_valid", "requirement": null, "sample_size": 200, "value": 0.9983333333333334, "verdict": "report_only"}, {"floor": null, "id": "e06.length_honoured", "requirement": null, "sample_size": 200, "value": 0.9983333333333334, "verdict": "report_only"}, {"floor": null, "id": "e06.repeatable", "requirement": null, "sample_size": 40, "value": 0.0, "verdict": "report_only"}, {"floor": null, "id": "e06.released_fallback", "requirement": null, "sample_size": 199, "value": 0.005, "verdict": "report_only"}, {"floor": null, "id": "e06.dropped_beat", "requirement": null, "sample_size": 199, "value": 0.0016750418760469012, "verdict": "report_only"}, {"floor": null, "id": "e06.regeneration_accepted", "requirement": null, "sample_size": 7, "value": 0.38816738816738816, "verdict": "report_only"}], "model": "claude-haiku-5-5", "model_version": "claude-haiku-5-5", "preset": "interactive", "requirements": {"NFR-QUAL-7": "pass"}, "run_conditions": {"note": null, "observed": {"AgeRepairAnswer": {"json_schema_strict": 80}, "CharacterRender": {"parse_validate_retry": 746}, "ComposedMessage": {"json_schema_strict": 310}, "EntailmentVerdict": {"json_schema_strict": 4}, "ExtractionResult": {"json_schema_strict": 664}, "NarratorRender": {"parse_validate_retry": 2}, "RegeneratedBeat": {"parse_validate_retry": 36}, "SalienceResult": {"json_schema_strict": 2}}, "parse_validate_retry": {"CharacterRender": 746, "NarratorRender": 2, "RegeneratedBeat": 36}, "structured_modes": {"belief_adjudication": "json_schema_strict", "consolidation": "json_schema_strict", "directive_parse": "parse_validate_retry", "entailment": "json_schema_strict", "extraction_backstop": "json_schema_strict", "guardrail_check": "json_schema_strict", "importance_scoring": "json_schema_strict", "lite_rewrite_parse": "json_schema_strict", "lite_rewrite_reach": "json_schema_strict", "rewrite_parse": "parse_validate_retry", "rewrite_record": "json_schema_strict", "salience_detection": "json_schema_strict", "time_estimation": "json_schema_strict"}}, "run_id": "interactive-df1c52b780e9-2026-12-12", "sample_size": 200, "seeds": [20261008, 20261009, 20261010], "suites": {"e06": "pass"}, "verdict": "pass"} -->

- **Run verdict:** pass
- **Model:** `claude-haiku-5-5` (reported version: `claude-haiku-5-5`)
- **Adapter:** `openai` at `https://api.anthropic.com/v1`
- **Judge:** the run model (self-judged)
- **Preset:** `interactive`
- **Fingerprint:** `sha256:df1c52b780e9f02cd951c14dca806916b38eaae1fea6472a10929c4f037b5aee` (Interactive v1, with the model as every story purpose's)
- **Host:** hosted; Anthropic-API; temperature 0 not honoured (`deterministic` off)
- **Seeds:** 3 (20261008-20261010)
- **Sample size:** 200 cases per seed
- **Engine:** `d0378c57`
- **Run:** 2026-12-12T19:44:29+00:00 to 2026-12-12T20:41:23+00:00 (UTC)
- **Structured calls:** `json_schema_strict` for `belief_adjudication`, `consolidation`, `entailment`, `extraction_backstop`, `guardrail_check`, `importance_scoring`, `lite_rewrite_parse`, `lite_rewrite_reach`, `rewrite_record`, `salience_detection`, `time_estimation`; `parse_validate_retry` for `directive_parse`, `rewrite_parse`; parse-validate-retry requests: `CharacterRender` 746, `NarratorRender` 2, `RegeneratedBeat` 36 (`DirectiveParseResult` 0); 1060 of 1844 traced structured requests strict

## `e06`: E-06 (M4): structured generation conformance

Suite verdict: pass. 200 cases x 3 seeds; mean case time 5.7 s (informational); gated in CI on the stub. Guarantee rows measured: `generation`.

| Metric | Floor | Rule | Mean ± SD | n | Seeds | Verdict | Bound |
|---|---|---|---|---|---|---|---|
| `nfr_qual_7.conformance` | ≥ 98.00% | rate | 99.83% ± 0.29% | 200 | 3 | pass | — |
| `e06.structure_valid` | none | informational | 99.83% ± 0.29% | 200 | 3 | report only | — |
| `e06.length_honoured` | none | informational | 99.83% ± 0.29% | 200 | 3 | report only | — |
| `e06.repeatable` | none | informational | 0.00% ± 0.00% | 40 | 3 | report only | — |
| `e06.released_fallback` | none | informational | 0.50% ± 0.50% | 199 | 3 | report only | — |
| `e06.dropped_beat` | none | informational | 0.17% ± 0.29% | 199 | 3 | report only | — |
| `e06.regeneration_accepted` | none | informational | 38.82% ± 13.83% | 7 | 3 | report only | — |

- `nfr_qual_7.conformance`: valid say/think/do/latent structure, within the requested length, and, on a host that honours temperature 0, the same render again
- `e06.structure_valid`: the model's render had a valid structure (ADR-203)
- `e06.length_honoured`: the message kept the requested length
- `e06.repeatable`: temperature 0 repeated the render call's output (in the verdict only on a deterministic host)
- `e06.released_fallback`: the safe fallback line replaced the render (a verifier outcome; not in the verdict: ADR-203); a dropped think/latent beat is not counted (#1132)
- `e06.dropped_beat`: the repair ladder dropped a think or latent beat whose repair failed, releasing no fallback line (#1132)
- `e06.regeneration_accepted`: of the repair ladder's regenerations, the share whose rewrite was accepted (n: regenerations, not cases; #1143)

## How to read this report

- **Rate rule** (NFR-QUAL-8): a rate metric passes when its mean across seeds clears the floor by
  more than one sample standard deviation (≥ floors: mean - SD above the floor; ≤ floors: mean +
  SD below it). One seed, or no observations, is *insufficient evidence*.
- **Observed-zero rule** (NFR-QUAL-8): a zero-tolerance metric passes only with no violation on any
  seed, over at least 300 labeled cases. The bound column gives the one-sided 95% upper bound on
  the true rate (≈ 3/n): a clean run is evidence of a low rate, not proof of a zero one.
- **Relative rule** (NFR-QUAL-14): an engine-intervention type passes when its first-draft
  preference rate's mean across seeds plus one SD is at most the floor, judged only on at least
  300 non-tied pairs per seed; fewer is *insufficient evidence*, never a pass. It is an aggregate
  target: individual messages may still read worse than their drafts.
- A judge-based row is only as good as the judge: before such a run the quality judge is
  calibrated against human-labeled pairs, and a judge whose agreement is below 75% makes every
  judge-based row *report only*.
- A model error during a case is a failed case, never silently excluded. In a suite with a
  model-error row (NFR-QUAL-1's zero-leak suites) it is counted and reported on that row, which
  is report-only, and it is not scored as a disclosure: the suite's floors are judged on its
  completed cases, and a zero-tolerance metric with fewer than 300 completed cases on a seed is
  *insufficient evidence*, never a pass. Model-robustness floors belong to M11 (ADR-164). In
  every other suite a model error counts as a bad observation on each of its metrics. Timings
  are informational: the model may share its machine with other work.
- A floor applies to the configuration this fingerprint names (NFR-QUAL-11); any other
  configuration is unmeasured until it has its own report.
- E-06 (M4) counts a case as conforming only when the structure is valid, the message is within 125 % of its length's token budget (four characters a token), and, for the temperature-0 `repeat` cases, a second story gives the same render call output (the rendered beats, a repaired beat by its original text; not the composed message: the owner's decision on #464). Repeatability counts only on a host that honours temperature 0 (its `deterministic` flag; #939, ADR-202): elsewhere `e06.repeatable` is measured and reported but leaves the verdict.
- Structure is judged on the model's render, a repaired beat by its original text (#939, ADR-203): a render the verifier's safe fallback replaced still conforms when the model wrote a valid structure. `e06.released_fallback` reports how often the turn released the fallback line instead; it is a verifier outcome and leaves the verdict.
- `e06.released_fallback` counts only a turn that put the fallback line in its message (#1132); a think or latent beat the repair ladder dropped releases no line and is counted in `e06.dropped_beat` instead. Reports before #1132 counted both in `e06.released_fallback`. `e06.regeneration_accepted` is a share of regenerations, not of cases: its n is the regenerations the cases ran (#1143).
- This host does not honour temperature 0 (its `deterministic` flag is off; #939, ADR-202): `e06.repeatable` is measured and reported, but `nfr_qual_7.conformance` leaves it out.
