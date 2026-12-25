#!/usr/bin/env python3
import argparse
import json
from pathlib import Path
import sys

from arbw_poc.phase3_evidence import validate_phase3_evidence


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--expected-commit", required=True)
    args = parser.parse_args()
    try:
        evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
        dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
        payload = validate_phase3_evidence(evidence, dataset, args.expected_commit)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"Phase 3 evidence verification failed: {exc}", file=sys.stderr)
        return 1

    print("PHASE3_ACCEPTANCE_EVIDENCE_V2=verified")
    print(f"dataset_version={payload['dataset_version']}")
    print(f"published_article_count={payload['published_article_count']}")
    for row in payload["candidates"]:
        print(
            f"candidate={row['config_id']} top5={row['quality']['top5_hits']}/20 "
            f"quality_pass={str(row['quality']['pass']).lower()} "
            f"p95_ms={row['performance']['p95_ms']} "
            f"performance_pass={str(row['performance']['pass']).lower()} "
            f"request_records={len(row['requests'])}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
