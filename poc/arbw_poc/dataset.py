from collections import Counter
from hashlib import sha256
import json
import re


KIND_COUNTS = {
    "tuning": {"direct_term": 2, "paraphrase": 2, "multi_concept": 2},
    "acceptance": {"direct_term": 7, "paraphrase": 7, "multi_concept": 6},
}
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
QUERY_FIELDS = {
    "id",
    "type",
    "query",
    "gold_article_ids",
    "gold_chunks",
    "rationale",
    "incorrect_boundary",
    "author",
}
GOLD_CHUNK_FIELDS = {"article_id", "chunk_index", "chunk_sha256"}
TOP_LEVEL_FIELDS = {"dataset_kind", "dataset_version", "dataset_sha256", "queries", "approvals"}


def canonical_dataset_body(dataset: dict) -> dict:
    return {
        "dataset_kind": dataset.get("dataset_kind"),
        "dataset_version": dataset.get("dataset_version"),
        "queries": dataset.get("queries"),
    }


def compute_dataset_sha256(dataset: dict) -> str:
    serialized = json.dumps(
        canonical_dataset_body(dataset),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256(serialized).hexdigest()


def _require_nonempty_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _validate_query(item: object) -> dict:
    if not isinstance(item, dict):
        raise ValueError("each query must be an object")
    missing = sorted(QUERY_FIELDS - item.keys())
    if missing:
        raise ValueError(f"query required fields missing: {', '.join(missing)}")
    unknown = sorted(item.keys() - QUERY_FIELDS)
    if unknown:
        raise ValueError(f"query contains unknown fields: {', '.join(unknown)}")
    _require_nonempty_string(item["id"], "query id")
    _require_nonempty_string(item["query"], "query body")
    _require_nonempty_string(item["rationale"], "rationale")
    _require_nonempty_string(item["incorrect_boundary"], "incorrect boundary")
    _require_nonempty_string(item["author"], "author")
    if item["type"] not in KIND_COUNTS["acceptance"]:
        raise ValueError("query type must be direct_term, paraphrase, or multi_concept")
    article_ids = item["gold_article_ids"]
    if not isinstance(article_ids, list) or not article_ids:
        raise ValueError("gold_article_ids must be a non-empty array")
    if any(not isinstance(value, int) or isinstance(value, bool) for value in article_ids):
        raise ValueError("gold_article_ids must contain integers")
    chunks = item["gold_chunks"]
    if not isinstance(chunks, list) or not chunks:
        raise ValueError("gold_chunks must be a non-empty array")
    for chunk in chunks:
        if not isinstance(chunk, dict) or set(chunk) != GOLD_CHUNK_FIELDS:
            raise ValueError("each gold chunk requires article_id, chunk_index, and chunk_sha256")
        if chunk["article_id"] not in article_ids:
            raise ValueError("gold chunk article_id must be included in gold_article_ids")
        if not isinstance(chunk["chunk_index"], int) or isinstance(chunk["chunk_index"], bool) or chunk["chunk_index"] < 0:
            raise ValueError("gold chunk_index must be a non-negative integer")
        if not isinstance(chunk["chunk_sha256"], str) or not SHA256_PATTERN.fullmatch(chunk["chunk_sha256"]):
            raise ValueError("gold chunk_sha256 must be a lowercase SHA-256")
    return item


def validate_dataset(dataset: dict, expected_kind: str) -> list[dict]:
    unknown_top_level = sorted(dataset.keys() - TOP_LEVEL_FIELDS)
    if unknown_top_level:
        raise ValueError(f"dataset contains unknown fields: {', '.join(unknown_top_level)}")
    if expected_kind not in KIND_COUNTS:
        raise ValueError("unsupported expected dataset kind")
    if dataset.get("dataset_kind") != expected_kind:
        raise ValueError(f"formal evaluation requires dataset_kind={expected_kind}")
    version = _require_nonempty_string(dataset.get("dataset_version"), "dataset_version")
    stored_hash = dataset.get("dataset_sha256")
    if not isinstance(stored_hash, str) or not SHA256_PATTERN.fullmatch(stored_hash):
        raise ValueError("dataset_sha256 must be a lowercase SHA-256")
    calculated_hash = compute_dataset_sha256(dataset)
    if stored_hash != calculated_hash:
        raise ValueError("dataset_sha256 does not match the canonical Query/Gold body")
    queries = dataset.get("queries")
    if not isinstance(queries, list):
        raise ValueError("queries must be an array")
    required_counts = KIND_COUNTS[expected_kind]
    if len(queries) != sum(required_counts.values()):
        raise ValueError(
            f"{expected_kind} dataset must contain exactly {sum(required_counts.values())} queries"
        )
    validated = [_validate_query(item) for item in queries]
    ids = [item["id"] for item in validated]
    if len(ids) != len(set(ids)):
        raise ValueError("query IDs must be unique")
    actual_counts = Counter(item["type"] for item in validated)
    if actual_counts != Counter(required_counts):
        raise ValueError(f"query type counts must be {required_counts}")

    approvals = dataset.get("approvals")
    if not isinstance(approvals, dict):
        raise ValueError("approvals are required")
    checks = (
        ("independent_review", "reviewer"),
        ("human_approval", "approver"),
    )
    for section_name, actor_field in checks:
        section = approvals.get(section_name)
        if not isinstance(section, dict) or section.get("approved") is not True:
            raise ValueError(f"{section_name} approval is required")
        _require_nonempty_string(section.get(actor_field), actor_field)
        if section.get("dataset_version") != version or section.get("dataset_sha256") != stored_hash:
            raise ValueError(f"{section_name} must target the same dataset version and SHA-256")
    if approvals["independent_review"]["reviewer"] != "ChatGPT":
        raise ValueError("independent reviewer must be ChatGPT")
    authors = {item["author"] for item in validated}
    reviewer = approvals["independent_review"]["reviewer"]
    approver = approvals["human_approval"]["approver"]
    if reviewer in authors or approver in authors or approver == reviewer:
        raise ValueError("author, independent reviewer, and final approver must be distinct")
    return validated
