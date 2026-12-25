# INC-2026-09-12 Phase 3 evidence contract violation

## Status

Closed. Remediation completed and formal Phase 3 evidence was re-established on 2026-09-12 JST. GitHub Issue #42 is the incident tracker.

## Severity

Major incident. Formal Phase 3 acceptance results produced before remediation are invalid as acceptance evidence.

## Detection

2026-09-12 JST, during review of Phase 3 run `34594326766` evidence.

## What happened

The approved PoC plan requires ranked search results with source article identifiers and raw E2E/section latency data to be retained so that quality and performance aggregates can be independently reproduced.

The Phase 3 implementation instead retained only:

- Query ID and a precomputed `top5_hit` boolean for quality; and
- aggregate performance statistics such as p50/p95/p99.

The ranked result references and per-request latency records were discarded. This prevented re-aggregation when a separate defect was found in the quality criterion implementation.

## Affected evidence

- Phase 3 run `34594326766`, local evidence `p3-34594326766-1`.
- Phase 3 run `34661636056`, started from main commit `dd556f4042c74c5cede1e85cefff23d373ba27df` before remediation.
- Phase 3 run `34664863353` completed after request-level evidence remediation but before shared kuro-pc Ollama workload observation was added; it is not formal NFR-PERF-01 evidence.

These runs may be retained for forensic/reference purposes, but MUST NOT be used as formal NFR-QLT-01 or NFR-PERF-01 acceptance evidence except that run `34664863353` may be retained as diagnostic/quality evidence only.

## Impact

The previously observed strict chunk-only values `14/20` and `12/20` cannot be corrected by re-aggregation because the Top-5 `article_id/chunk_index` rows were not stored.

The reported performance percentiles also cannot be independently recomputed because the 100 measured request latency values were not stored.

No corruption of the approved acceptance dataset, WordPress source articles, secrets, or runtime database was identified. The completed affected run reported `restore_status=restored` and passed the sensitive-data scan.

## Root cause

The implementation over-applied data minimization. Requirements that prohibit Query text, article/chunk body, vectors, secrets, endpoint values, and model digest from evidence were incorrectly translated into deletion of non-sensitive audit metadata that the PoC plan explicitly requires.

The process control also failed: the PoC Plan §12 evidence requirements were not represented as executable schema/CI contract tests. CI therefore accepted an internally consistent but incomplete evidence schema.

A further performance-control gap was identified during remediation: kuro-pc Ollama is shared with another project and may execute a non-ARBW model concurrently. That workload can distort ARBW Embedding/E2E latency. Phase 3 therefore now observes Ollama workload state and refuses to declare formal NFR-PERF-01 PASS when the environment is contaminated or the observation itself fails.

## Containment

1. Freeze all Phase 3 acceptance conclusions generated before the remediation merge.
2. Do not change `acceptance-v1`, its dataset SHA, NFR-QLT-01, or NFR-PERF-01 to make old results pass.
3. Preserve old local evidence only as invalidated forensic material.
4. Do not promote any old Phase 3 aggregate into basic design/traceability.
5. Do not stop or unload another project's Ollama model; observe shared workload instead and separate quality from performance validity.

## Corrective action

The remediated Phase 3 evidence retains, for every warm-up and measured request:

- phase (`warmup` or `measured`);
- round;
- Query ID;
- success/failure and HTTP status;
- request ID when available;
- caller requested limit, ARBW applied limit, and returned count;
- client-observed E2E plus server-side Embed, Vector, Format, and server-total timings;
- ranked result references containing only `rank`, `article_id`, and `chunk_index`; and
- safe Ollama workload observations at the defined Phase 3 boundaries.

The evidence MUST NOT retain Query text, article/chunk text, source URL/title, vectors, endpoint values, model digest, Authorization data, credentials, or secrets.

A strict verifier rejects evidence when request-level records or workload observations are missing, malformed, incomplete, contain unexpected fields, or cannot independently reproduce the stored quality/performance aggregates from the approved acceptance dataset.

## Prevention

- Add an executable evidence-contract test derived from PoC Plan §12.
- Require re-aggregation tests that tamper with stored aggregate values and confirm verifier failure.
- Require re-aggregation tests that tamper with ranked result references or latency records and confirm verifier failure.
- Require formal performance validity to depend on a clean observed shared-Ollama environment.
- Treat an aggregate-only acceptance evidence schema as invalid by definition.
- Keep security filtering and auditability requirements separate: safe identifiers/metrics are required evidence, not sensitive content.

## Formal recovery run

Formal Phase 3 run: `34670077538`

Target commit: `5c647cf38dacc52d9f928f784b2e14fc8aa70fd2`

Dataset: `acceptance-v1`

Published corpus: `70` articles

The workflow and v2 verifier both completed successfully. Safe evidence was retained on Luna and passed the sensitive-data scanner. Each candidate retained `120` request records and the quality/performance aggregates were independently reproduced from the stored evidence.

Results:

- `chunk700-overlap0`: Top-5 `18/20`, NFR-QLT-01 PASS, p95 E2E `248.552002 ms`, NFR-PERF-01 PASS.
- `chunk700-overlap100`: Top-5 `18/20`, NFR-QLT-01 PASS, p95 E2E `267.276555 ms`, NFR-PERF-01 PASS.

Under the shared-Ollama workload contract, formal performance PASS is possible only when all required workload observations succeed and no non-ARBW model is observed. Therefore the successful formal performance result also confirms that the run satisfied the clean-environment gate.

Runtime end state was verified as:

- `aixiac`: Stopped
- `poc`: Running
- `arbw-poc`: Stopped

Runtime configuration was restored and the existing ASFNPS VM state was preserved.

## Exit criteria

All exit criteria were satisfied:

1. remediation PRs were merged with CI GREEN;
2. corrected Phase 3 workflow ran against the merged remediation commit;
3. safe request-level evidence passed the sensitive-data scan and strict verifier;
4. quality and performance aggregates were reproduced from stored request-level evidence plus approved `acceptance-v1`;
5. runtime DB restore and VM non-interference were verified;
6. Issue #42 was updated with the formal run ID, results, and merge commit; and
7. only the remediated formal run `34670077538` is used as Phase 3 acceptance evidence.
