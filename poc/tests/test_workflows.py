from pathlib import Path
import re

import pytest
import yaml


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_ROOT = REPOSITORY_ROOT / ".github" / "workflows"
pytestmark = pytest.mark.repository_only


def load_workflow(name: str) -> dict[str, object]:
    content = (WORKFLOW_ROOT / name).read_text(encoding="utf-8")
    loaded = yaml.load(content, Loader=yaml.BaseLoader)
    assert isinstance(loaded, dict)
    return loaded


def workflow_runs(workflow: dict[str, object], job_name: str) -> str:
    jobs = workflow["jobs"]
    assert isinstance(jobs, dict)
    job = jobs[job_name]
    assert isinstance(job, dict)
    steps = job["steps"]
    assert isinstance(steps, list)
    return "\n".join(
        step.get("run", "") for step in steps if isinstance(step, dict)
    )


def assert_actions_are_pinned(workflow_path: Path) -> None:
    content = workflow_path.read_text(encoding="utf-8")
    uses = re.findall(r"^\s*-?\s*uses:\s*([^\s#]+)", content, flags=re.MULTILINE)
    assert uses
    assert all(re.fullmatch(r"[^@]+@[0-9a-f]{40}", value) for value in uses)


def test_macos_ci_reuses_repository_verification_contract() -> None:
    workflow = load_workflow("ci.yml")
    triggers = workflow["on"]
    assert isinstance(triggers, dict)
    assert set(triggers) == {"pull_request", "workflow_dispatch"}
    jobs = workflow["jobs"]
    assert isinstance(jobs, dict)
    for name in ("repository-verification", "manufacturing-postgres-contract"):
        job = jobs[name]
        assert isinstance(job, dict)
        # ARBW専用のmacOS CI Runnerで実行する。Linux VMへ戻さない。
        assert job["runs-on"] == ["self-hosted", "macOS", "X64", "arbw-ci-macos"]
        steps = job["steps"]
        assert isinstance(steps, list) and isinstance(steps[0], dict)
        assert steps[0]["name"] == "Verify isolated ARBW CI macOS runner"
        assert 'test "$(id -un)" = _arbw_ci' in steps[0]["run"]
        assert 'test "${RUNNER_NAME:-}" = luna-arbw-ci-macos' in steps[0]["run"]
        assert 'test "$HEAD_REPO" = "$REPO"' in steps[0]["run"]
        assert "github.event.pull_request.head.repo.full_name" in steps[0]["env"]["HEAD_REPO"]
        assert not any("actions/setup-python@" in str(step.get("uses", "")) for step in steps)
        assert "python3.13 -m venv" in workflow_runs(workflow, name)
    pg_job = jobs["manufacturing-postgres-contract"]
    assert "services" not in pg_job
    assert "manufacturing/ci/run_disposable_pg_macos.sh" in workflow_runs(workflow, "manufacturing-postgres-contract")

    runs = workflow_runs(workflow, "repository-verification")
    assert "--requirement poc/requirements.lock" in runs
    assert "verify_lock.py" in runs and "--installed" in runs
    assert "pytest -p no:cacheprovider -q poc/tests" in runs
    assert "pytest -p no:cacheprovider -q poc/tests/test_runtime_scripts.py" in runs
    assert "bash -n poc/scripts/*.sh" in runs
    assert "python -m compileall -q poc/arbw_poc poc/scripts" in runs
    assert 'git diff --check "$BASE_COMMIT" HEAD' in runs
    assert "git diff --check HEAD^ HEAD" in runs
    assert "verify_no_sensitive_evidence.py ." in runs
    assert_actions_are_pinned(WORKFLOW_ROOT / "ci.yml")


def test_ci_limits_macos_runner_load() -> None:
    workflow = load_workflow("ci.yml")
    triggers = workflow["on"]
    assert isinstance(triggers, dict)
    pull_request = triggers["pull_request"]
    assert isinstance(pull_request, dict)
    # Draft PRでも実行する（専用macOS Runnerで作業中もテストする）
    assert "types" not in pull_request
    assert pull_request["paths-ignore"] == ["docs/**", "**/*.md"]

    concurrency = workflow["concurrency"]
    assert isinstance(concurrency, dict)
    assert concurrency["cancel-in-progress"] == "true"
    assert "github.event.pull_request.number" in concurrency["group"]

    jobs = workflow["jobs"]
    assert isinstance(jobs, dict)
    assert set(jobs) == {"repository-verification", "manufacturing-postgres-contract"}
    for job in jobs.values():
        assert isinstance(job, dict)
        assert "if" not in job
        assert int(job["timeout-minutes"]) <= 15


def test_only_approved_actions_workflows_exist() -> None:
    """2026-11-18: macOS CI integrated into ci.yml; remove temporary candidate."""
    approved = {
        "ci.yml",
        "claude-review.yml",
        "deploy-arbw-n8n.yml",
        "run-arbw-n8n.yml",
        "run-arbw-n8n-comment.yml",
    }
    actual = {
        path.name for path in WORKFLOW_ROOT.iterdir()
        if path.is_file()
    }
    assert actual == approved
    # Approved workflows must not expose the old arbitrary commit input.
    for name in approved:
        workflow = load_workflow(name)
        triggers = workflow["on"]
        assert isinstance(triggers, dict)
        dispatch = triggers.get("workflow_dispatch", {})
        assert "target_commit" not in (dispatch or {}).get("inputs", {})


def test_a_merge_no_longer_starts_any_luna_workflow() -> None:
    """Retained n8n Actions maintain their owner gates and safe triggers."""
    workflows = sorted(
        [*WORKFLOW_ROOT.glob("*.yml"), *WORKFLOW_ROOT.glob("*.yaml")]
    )
    assert workflows
    unattended = {
        "push",
        "schedule",
        "workflow_run",
        "pull_request_target",
        "repository_dispatch",
    }
    for path in workflows:
        workflow = load_workflow(path.name)
        triggers = workflow["on"]
        names = {triggers} if isinstance(triggers, str) else set(triggers)
        if path.name == "deploy-arbw-n8n.yml":
            # ARBWの新しい配備だけ、オーナーマージ済みPRのclosedを許可する。
            assert names == {"pull_request"}, path.name
            assert isinstance(triggers, dict)
            assert triggers["pull_request"]["types"] == ["closed"]
            deploy = workflow["jobs"]["deploy"]
            gate = deploy.get("if", "")
            assert "github.event.pull_request.merged == true" in gate
            assert "github.event.pull_request.merged_by.login == github.repository_owner" in gate
            continue
        if path.name == "claude-review.yml":
            # 自動レビューだけ、人の操作なしのきっかけを許可する。動くのは luna ではなく
            # kuro-pc で、kuro-pc 側のフックが中身を承認済みの写しと照合してから動かすため。
            assert names == {"workflow_run", "pull_request_target", "issue_comment"}, path.name
            assert workflow["permissions"] == {}
            jobs = workflow["jobs"]
            assert isinstance(jobs, dict)
            assert set(jobs) == {"claude-review"}
            job = jobs["claude-review"]
            assert "uses" not in job
            assert job["runs-on"] == ["self-hosted", "kuro-pc-review"]
            steps = job["steps"]
            assert isinstance(steps, list)
            assert len(steps) == 1
            step = steps[0]
            assert "uses" not in step
            assert "checkout" not in str(step)
            assert step["run"].strip() == 'python3 "$HOME/runner-hooks/review.py"'
            continue
        assert not names & unattended, path.name
        # Reusable-workflow caller jobs have "uses" rather than "runs-on".
        # Only the explicitly reviewed owner-comment entrypoint may call
        # the existing owner-gated n8n runner.
        for job in workflow["jobs"].values():
            if "uses" in job:
                assert path.name == "run-arbw-n8n-comment.yml"
                assert job["uses"] == "./.github/workflows/run-arbw-n8n.yml"
        runners = {
            label
            for job in workflow["jobs"].values()
            if "runs-on" in job
            for label in (
                [job["runs-on"]]
                if isinstance(job["runs-on"], str)
                else job["runs-on"]
            )
        }
        if "luna" in runners:
            if path.name == "run-arbw-n8n.yml":
                assert names == {"workflow_dispatch", "workflow_call"}
            else:
                assert names == {"workflow_dispatch"}, path.name
