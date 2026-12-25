# Phase 3 Evidence Contract

Status: normative execution profile for `ARBW_PoC_Plan.md` §12 after Incident #42.

This document does not change Phase 3 acceptance criteria. It makes the already-approved evidence requirements executable and unambiguous.

## 1. Scope

Applies to every Phase 3 acceptance candidate run.

The authoritative acceptance dataset remains `docs/poc/query-gold/acceptance.json`. Query/Gold content, dataset SHA, NFR-QLT-01, and NFR-PERF-01 are not changed by this contract.

## 2. Required request-level evidence

Each candidate must retain exactly 120 request records: 20 warm-up requests and 100 measured requests (20 queries × 5 rounds).

Each request record must contain only:

- `phase`: `warmup` or `measured`
- `round`: `0` for warm-up, `1..5` for measured rounds
- `query_id`
- `started_at`
- `completed_at`
- `success`
- `http_status`
- `error_type` for failed requests
- `request_id` when returned by ARBW
- `requested_limit`
- `applied_limit` when the search completed normally
- `returned_count`
- `embed_ms` when the search completed normally
- `vector_ms` when the search completed normally
- `format_ms` when the search completed normally
- `server_total_ms` when the search completed normally
- `e2e_ms`: client-observed request/response E2E for both success and failure
- `results`: ordered result references

`server_total_ms` is the server-side search-path duration through response-model construction. `e2e_ms` is measured by the loopback Phase 3 client around the complete HTTP request and is the value used for NFR-PERF-01. `embed_ms`, `vector_ms`, and `format_ms` preserve the available server-side section observations required by PoC Plan §7.2. The current minimal PoC has no separate authentication/authorization handler; this contract does not fabricate an Auth duration. That implementation gap, if relevant to production design, remains a separate follow-up and is not hidden by the Phase 3 result.

Each result reference contains only:

- `rank`
- `article_id`
- `chunk_index`

The record must not contain Query text, article/chunk text, source URL/title, vector values, endpoint values, model digest, headers, Authorization data, credentials, or secrets.

## 3. Quality re-aggregation

NFR-QLT-01 is evaluated only from measured round 1.

For each Query ID, Top-5 is a hit when at least one ranked result in positions 1..5 has a Gold article ID from the approved acceptance dataset, or otherwise satisfies the approved Gold-chunk condition for that candidate configuration.

The stored quality aggregate is valid only when an independent verifier reproduces the same per-query hit flags, hit count, and pass/fail value from request-level evidence and the approved acceptance dataset.

## 4. Performance re-aggregation

NFR-PERF-01 uses the 100 measured request records only. Warm-up records are excluded.

For each measured request:

- a successful normal response contributes its stored client-observed `e2e_ms` to latency statistics;
- a failed request contributes a failure count and retains its observed `e2e_ms`, but that latency is excluded from the normal-success percentile population.

The verifier must independently reproduce attempt count, success/failure counts, `within_2000ms`, p50, p95, p99, maximum, and latency-only pass/fail using the nearest-rank method defined by the PoC plan.

### 4.1 Shared Ollama workload control

The Ollama service on kuro-pc is a shared resource. ARBW uses the fixed Qwen embedding model, while another project may load or execute a different Ollama model on the same kuro-pc. That can consume CPU/GPU/memory bandwidth and distort ARBW Embedding/E2E latency without changing ARBW code or the acceptance dataset.

ARBW must not stop, unload, or otherwise control another project's model. Instead, each Phase 3 candidate records safe Ollama `/api/ps` observations at these twelve boundaries:

- before and after warm-up;
- before and after each measured round 1..5.

Each observation stores only stage, timestamp, success/failure classification, and loaded model names. Endpoint values, manifest digests, sizes, memory/VRAM values, request content, and credentials are not retained.

Performance is formally evaluable only when all twelve observations succeed and no loaded model other than the fixed ARBW embedding model is observed. If another model is observed, or an observation cannot be obtained:

- request-level latency data and latency-only statistics are retained for diagnosis;
- `latency_pass` reports only the numeric NFR-PERF-01 latency condition;
- `environment_clean=false` and formal performance `pass=false`;
- NFR-PERF-01 must not be declared satisfied from that candidate run;
- NFR-QLT-01 remains independently evaluable when the ranked search evidence itself is complete and valid.

This is deliberately conservative: a loaded non-ARBW model is treated as a potential performance confounder even if its exact compute utilization cannot be reconstructed from Ollama `/api/ps`.

## 5. Structural invariants

The verifier must reject the evidence unless all are true:

- exactly two configured candidates are present in the expected order;
- each candidate has exactly 120 request records;
- every approved Query ID occurs exactly once in warm-up round 0 and once in each measured round 1..5;
- successful records have HTTP 200, a non-empty request ID, the expected applied result limit, valid non-negative Embed/Vector/Format/server-total/client-E2E timing values, and ordered ranks without gaps;
- failure records carry a safe failure classification and client-observed E2E, but do not carry successful-response internal timing/result metadata;
- exactly twelve ordered Ollama workload observations exist for each candidate;
- the Ollama workload aggregate is independently reproducible from those observations;
- stored aggregate quality and performance values exactly match independent re-aggregation;
- dataset version/SHA and target Git commit match the run contract;
- runtime restore and VM non-interference fields satisfy the existing PoC contract.

Missing request-level evidence, missing Ollama workload evidence, or aggregate-only evidence is a hard failure.

## 6. Security invariant

Auditability and data minimization are separate requirements.

Safe numeric/identifier metadata required for reproducibility must be retained. Sensitive content remains prohibited. Repository and Luna evidence continue to pass the existing sensitive-data scanner before a run may be accepted.

## 7. Incident boundary

Runs `34594326766` and `34661636056` predate the request-level executable evidence contract and are invalidated for formal Phase 3 acceptance. They may be retained only for incident analysis.

Run `34664863353` was started after request-level evidence remediation but before shared-kuro-pc Ollama workload observation was added. It must not be used to declare NFR-PERF-01 satisfied. If its evidence is otherwise complete, it may be retained only as diagnostic/quality evidence; the first run under the workload-observation contract is the formal performance candidate.
