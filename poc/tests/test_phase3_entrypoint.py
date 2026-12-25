import json

import arbw_poc.phase3_runner as runner


def test_phase3_main_returns_zero_after_successful_run(monkeypatch, tmp_path) -> None:
    dataset_path = tmp_path / "acceptance.json"
    vm_state_path = tmp_path / "vm-state.json"
    output_path = tmp_path / "result.json"
    dataset_path.write_text("{}", encoding="utf-8")
    vm_state_path.write_text("{}", encoding="utf-8")

    async def successful_run(_dataset, context):
        return {
            "run_id": context["run_id"],
            "target_git_commit": context["target_git_commit"],
            "config_id": "phase3-acceptance",
            "captured_at": "2026-09-12T00:00:00+00:00",
            "execution_command": context["execution_command"],
            "exit_code": 0,
            "vm_state": context["vm_state"],
            "status": "ok",
            "dataset_version": "acceptance-v1",
            "dataset_sha256": "a" * 64,
            "published_article_count": 70,
            "candidate_count": 2,
            "result_limit": 5,
            "candidates": [],
            "restore_status": "restored",
            "end_state_configuration": "chunk800-overlap0",
        }

    monkeypatch.setattr(runner, "run_phase3", successful_run)
    monkeypatch.setattr(
        runner.sys,
        "argv",
        [
            "phase3_runner",
            str(dataset_path),
            "--run-id",
            "test-run",
            "--target-git-commit",
            "b" * 40,
            "--vm-state",
            str(vm_state_path),
            "--output",
            str(output_path),
        ],
    )

    assert runner.main() == 0
    assert json.loads(output_path.read_text(encoding="utf-8"))["status"] == "ok"


def test_top5_quality_accepts_correct_article_even_if_chunk_differs() -> None:
    item = {"gold_article_ids": [10]}
    payload = {"results": [{"article_id": 10, "chunk_index": 99}]}

    assert runner.top5_matches_gold(item, payload, {(10, 2)}) is True


def test_top5_quality_accepts_mapped_gold_chunk_and_rejects_unrelated_result() -> None:
    item = {"gold_article_ids": [10]}
    assert runner.top5_matches_gold(
        item,
        {"results": [{"article_id": 20, "chunk_index": 3}]},
        {(20, 3)},
    ) is True
    assert runner.top5_matches_gold(
        item,
        {"results": [{"article_id": 30, "chunk_index": 1}]},
        {(20, 3)},
    ) is False
