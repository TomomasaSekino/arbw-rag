# Phase 4 External Call Evidence Contract

## Status

Proposed for Phase 4 implementation and formal execution.

## Purpose

Phase 4 verifies the approved PoC Plan requirements for Embedding external calls (IF-03 / IF-05). It measures real successful latency against the selected Phase 3 configuration and uses deterministic fault injection for timeout/failure/retry behavior. It does not change the approved search architecture or acceptance thresholds.

## Fixed inputs

- Selected DOPEN-01 candidate: `chunk700-overlap0`
- Search result limit: `5`
- Acceptance dataset: `acceptance-v1`
- Acceptance dataset SHA-256: `53fcf4215b234a12079655661d8d781ff232631fb18dd70a8f3a568627e84ae1`
- Formal Phase 3 basis: run `34670077538`
- Query embedding prompt and fixed Embedding generation condition remain unchanged.
- IF-05 retry remains `0` by approved design. Phase 4 measures only its timeout candidate.
- IF-03 retry candidates are `0 / 1 / 2` and are compared only as PoC candidates; the production client is not changed by the measurement harness.

The Phase 3 result showed equal quality (`18/20`) for `chunk700-overlap0` and `chunk700-overlap100`, while `chunk700-overlap0` had lower Phase 2 processing/storage cost and lower Phase 3 p95 E2E. Phase 4 therefore uses `chunk700-overlap0` as the single selected configuration.

## Normal measurement

### IF-03

The current published WordPress corpus is fetched under the same PoC safety boundary as Phase 3 and re-chunked with `700 / overlap 0`. The pre-run runtime database is snapshotted first and restored after Phase 4, so the temporary full-corpus index does not become the runtime end state.

Every document chunk is sent through the real configured Embedding service. The run retains safe request-level evidence:

- request identifier
- per-article call index
- start/end timestamps
- success/failure
- error type on failure
- successful call latency

For each article it also retains:

- article ID
- chunk / embedding count
- total Embedding time
- repository write/index time
- article wall-clock time
- 30-second budget result

Article text, chunk text, vectors, endpoint, model digest, DSN and credentials are not evidence.

### IF-05

The approved 20-query acceptance set is used as input without writing Query text to evidence. Search runs against the same temporary full published corpus indexed by the IF-03 normal measurement.

- warm-up: 20 requests, excluded from decision
- measured: 20 queries x 5 rounds = 100 requests
- concurrency: 1
- result limit: 5

Each measured record retains only Query ID and timing/status metadata:

- round
- Query ID
- success / HTTP status
- client-observed E2E
- server-reported Embed / Vector / Format / server total
- non-IF-05 E2E derived as `client E2E - Embed`

The Query body and ranked search result content are not needed for Phase 4 and are not retained.

## Shared Ollama workload gate

The run observes the shared kuro-pc Ollama workload before/after IF-03 and at the normal IF-05 warm-up/round boundaries.

If observation fails or a non-ARBW model is observed:

- raw latency evidence is retained locally;
- fault-injection evidence may still be diagnostically useful;
- timeout/retry values are not accepted as formal Phase 4 decisions;
- the formal run must be repeated.

ARBW must not stop/unload ASFNPS or another project's model.

## Fault injection

Each required fault is executed at least three times.

### IF-05

The actual ARBW search function is executed with the Embedding external-call boundary replaced by deterministic HTTP fault injection. Repository construction/search is forbidden after an Embedding failure.

Cases:

- timeout
- connection failure
- HTTP 429
- HTTP 5xx
- invalid JSON
- dimension mismatch
- generation-condition mismatch

Required result for every repetition:

- HTTP 503 / `IERR-07`
- no Vector search
- no data change
- no automatic retry

### IF-03 transient retry comparison

Transient cases:

- timeout
- connection failure
- HTTP 429
- HTTP 5xx

Each case is executed three times for retry candidates `0 / 1 / 2`. The first external call fails and the next attempt succeeds, so recovery behavior is deterministic.

Requirements:

- retry 0 must not recover;
- retry 1 and retry 2 must recover;
- a failed article must not call repository replacement;
- no partial commit is allowed.

### IF-03 non-retryable failures

The harness is configured with retry candidate `2` to prove that the following failures are still not retried:

- HTTP 400
- invalid JSON
- dimension mismatch
- generation-condition mismatch

Each is executed three times. Exactly one external-call attempt is permitted and no repository replacement is permitted.

## Decision rules

### IF-05 timeout

1. Calculate real successful IF-05 p99 by nearest-rank.
2. Round p99 upward to the next 10 ms.
3. Calculate non-IF-05 E2E p95 from the same 100 measured requests.
4. Calculate the upper bound as `2000 ms - non-IF-05 E2E p95`, rounded downward to 10 ms.
5. If the rounded p99 candidate exceeds the upper bound, record that no Phase 4 timeout value is viable.
6. IF-05 retry remains `0`.

### IF-03 timeout

1. Calculate real per-call successful IF-03 p99 by nearest-rank.
2. Round p99 upward to the next 100 ms.
3. Retain article wall-clock measurements including Embedding calls and repository write/index.

### IF-03 retry

Retry candidates are compared by deterministic transient recovery rate. The selected candidate is the smallest retry count that:

- improves recovery over retry `0`; and
- keeps the measured maximum normal article time plus one transient timeout allowance per retry within the 30-second NFR-PERF-03 budget.

If no candidate satisfies both conditions, retry remains unresolved and is returned to the subsequent design decision.

## Evidence and auditability

Formal evidence is retained on Luna only and must be independently re-aggregatable.

Required top-level evidence includes:

- run ID / target commit / execution command
- VM state
- dataset version / SHA
- selected configuration / result limit
- article count
- safe Ollama workload observations
- IF-03 raw latency records, article measurements, fault records, derived decision
- IF-05 100 measured request records, fault records, derived decision
- runtime restore status / end-state configuration

Forbidden evidence includes:

- Query body
- article/chunk body
- raw HTML / normalized content
- URL / title
- Embedding vectors
- Embedding endpoint
- model digest
- DSN
- Authorization information
- credentials / secrets

The strict verifier must reject missing raw records, aggregate-only evidence, tampered aggregate values, incomplete fault repetitions, unexpected retry behavior, dataset mismatch, selected-configuration mismatch, contaminated shared-Ollama environment, or failed runtime restoration.

## Runtime safety

- `aixiac` must remain stopped.
- ASFNPS `poc` must remain running and unchanged.
- `arbw-poc` may be started only for the run and must be stopped at the end.
- `runtime.env` must not be modified.
- The runtime database is restored to its pre-run configuration even after the selected configuration has been temporarily indexed.
- No GitHub artifact containing Phase 4 raw evidence is uploaded.

## Exit criteria

Phase 4 is complete when:

1. normal IF-03 and IF-05 measurements complete in a clean shared-Ollama environment;
2. all required fault cases complete three repetitions;
3. IF-05 IERR-07 / no-vector / no-retry behavior is verified;
4. IF-03 partial-commit prevention and retry/non-retry behavior are verified;
5. timeout/retry candidates are independently reproduced by the strict verifier;
6. runtime restoration and VM non-interference are verified; and
7. the resulting values are recorded for Phase 5 and subsequent basic-design/traceability reflection.
