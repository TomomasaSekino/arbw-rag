"""Issue #113: migration運用とEmbedding API構成の静的契約。実DBには接続しない。"""
import importlib.util
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "manufacturing/deploy/deploy_arbw_n8n.py"


def load_deploy():
    spec = importlib.util.spec_from_file_location("arbw_deploy_issue113", DEPLOY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_renderers_and_approved_model_selection():
    deploy = load_deploy()
    assert deploy.MODEL_SELECTION["dimensions"] == 1024
    assert deploy.MODEL_SELECTION == {
        "approved": True,
        "provider": "voyage",
        "model": "voyage-4-large",
        "dimensions": 1024,
        "revision": "2026-11-16",
    }
    items = deploy.migration_payload()
    assert len(items) == 17
    assert [x["order"] for x in items] == list(range(1, 18))
    assert items[0]["id"] == "0001_initial_schema"
    assert items[-4]["id"] == "0014_tx06_condition_lock"
    assert items[-3]["id"] == "0015_article_keyword"
    assert items[-2]["id"] == "0016_article_api"
    assert items[-1]["id"] == "0017_single_workflow"
    assert all("BEGIN;" in x["sql"] and "COMMIT;" in x["sql"] for x in items)
    assert "1024" in items[0]["sql"]
    assert "to_regclass" in items[0]["check_sql"]
    assert "schema_migration" in items[1]["check_sql"]


def test_asfnps_restricted_windows_jst_are_20_to_35_inclusive():
    # 実行スクリプトと同じ場所からimportできるよう明示して境界値をテストする。
    sys.path.insert(0, str(DEPLOY.parent))
    try:
        spec = importlib.util.spec_from_file_location(
            "arbw_run_issue113", DEPLOY.parent / "run_arbw_workflow.py"
        )
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
    finally:
        sys.path.pop(0)
    for hour in (7, 12, 19):
        for minute, expected in ((19, False), (20, True), (35, True), (36, False)):
            assert runner.forbidden_now(datetime(2026, 11, 16, hour, minute)) is expected
    assert not runner.forbidden_now(datetime(2026, 11, 16, 6, 35))
    source = (DEPLOY.parent / "run_arbw_workflow.py").read_text(encoding="utf-8")
    for period in ("07:20-07:35", "12:20-12:35", "19:20-19:35"):
        assert period in source
    assert "07:00-07:35" not in source
