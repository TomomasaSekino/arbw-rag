# Phase 3 Final Chunk Selection

## Status

Proposed. Human approval is established by merging the PR that introduces this record to `main`.

## Formal evidence basis

- Formal Phase 3 run: `34670077538`
- Target commit: `5c647cf38dacc52d9f928f784b2e14fc8aa70fd2`
- Dataset: `acceptance-v1`
- Published corpus: `70` articles
- Evidence verifier: `PHASE3_ACCEPTANCE_EVIDENCE_V2=verified`

## Candidate comparison

| Candidate | Top-5 | Quality | Phase 3 p95 E2E | Performance | Phase 2 capacity | Phase 2 ingest tendency |
|---|---:|---|---:|---|---:|---|
| `chunk700-overlap0` | 18/20 | PASS | 248.552002 ms | PASS | about 0.52 GB / 1,000 articles | lower processing cost |
| `chunk700-overlap100` | 18/20 | PASS | 267.276555 ms | PASS | about 0.60 GB / 1,000 articles | higher processing cost |

Both candidates satisfy NFR-QLT-01 and NFR-PERF-01. No measurable quality benefit was established for overlap 100.

## Decision

Adopt:

`chunk700-overlap0`

Rationale:

- quality is tied at 18/20;
- overlap 100 has no demonstrated quality advantage;
- overlap 0 produces fewer chunks and lower projected storage;
- overlap 0 had lower Phase 2 processing cost;
- overlap 0 also had the lower formal Phase 3 p95 E2E.

This selection fixes the DOPEN-01 candidate used by Phase 4 and Phase 5. It does not change the approved Query/Gold dataset or any NFR threshold.
