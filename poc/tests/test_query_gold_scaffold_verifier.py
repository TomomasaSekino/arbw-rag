import importlib.util
import json
from pathlib import Path

import pytest


COMMIT = "a" * 40


def load_verifier():
    path = Path(__file__).resolve().parents[1] / "scripts" / "verify_query_gold_scaffold.py"
    spec = importlib.util.spec_from_file_location("verify_query_gold_scaffold", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def payload() -> dict:
    articles = []
    for index in range(6):
        article_id = 100 + index
        articles.append(
            {
                "article_id": article_id,
                "source_url": f"https://site-a.example/article-{index}/",
                "chunk_count": 3 + index,
                "gold_chunk": {
                    "article_id": article_id,
                    "chunk_index": 0,
                    "chunk_sha256": f"{index + 1:x}" * 64,
                },
            }
        )
    return {
        "run_id": "qg-1",
        "target_git_commit": COMMIT,
        "config_id": "query-gold-scaffold",
        "captured_at": "2026-09-10T10:00:00+00:00",
        "execution_command": "python -m arbw_poc.query_gold_scaffold",
        "exit_code": 0,
        "vm_state": {
            "aixiac": "stopped",
            "arbw-poc": "running",
            "poc": "running_unchanged",
        },
        "status": "ok",
        "baseline_configuration": "chunk640-overlap64",
        "article_count": 6,
        "articles": articles,
    }


def test_verifier_accepts_only_six_safe_article_identities() -> None:
    verifier = load_verifier()
    result = verifier.validate(payload(), COMMIT)
    assert result["article_count"] == 6


def test_verifier_rejects_article_body_or_extra_fields() -> None:
    verifier = load_verifier()
    evidence = payload()
    evidence["articles"][0]["content_html"] = "body"
    with pytest.raises(ValueError):
        verifier.validate(evidence, COMMIT)


def test_verifier_rejects_nonzero_gold_chunk_index() -> None:
    verifier = load_verifier()
    evidence = payload()
    evidence["articles"][0]["gold_chunk"]["chunk_index"] = 1
    with pytest.raises(ValueError):
        verifier.validate(evidence, COMMIT)


def test_verifier_stdout_contains_identity_but_no_article_body(tmp_path, monkeypatch, capsys) -> None:
    verifier = load_verifier()
    path = tmp_path / "scaffold.json"
    path.write_text(json.dumps(payload()), encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        ["verify_query_gold_scaffold.py", str(path), "--expected-commit", COMMIT],
    )
    assert verifier.main() == 0
    stdout = capsys.readouterr().out
    assert "QUERY_GOLD_SCAFFOLD=verified" in stdout
    assert "gold_chunk_sha256=" in stdout
    assert "content_html" not in stdout
    assert "raw_html" not in stdout
    assert "normalized_content" not in stdout
    assert "vector" not in stdout
