# ARBW GitHub Actions PoCワークフロー整理

**設計側判断（2026-11-17）**

2026-09のPoC検証が完了したため、以下の11本の旧Actionsワークフローを削除する。これらの `workflow_dispatch` は `inputs.target_commit` を受け取り、lunaのself-hosted runnerで任意のコミットをチェックアウトして実行可能であるため、維持すると不要な実行面と安全上のリスクになる。

## 削除するPoC専用ワークフロー（11本）

- `embedding-migration.yml`
- `luna-machine-verification.yml`
- `phase2-capacity.yml`
- `phase2-measurement.yml`
- `phase2-tuning-quality.yml`
- `phase3-acceptance.yml`
- `phase4-external-calls.yml`
- `phase5-final.yml`
- `phase5-safe-report.yml`
- `query-gold-scaffold.yml`
- `wordpress-real-article-smoke.yml`

## 維持するActionsワークフロー（4本）

- `ci.yml`
- `deploy-arbw-n8n.yml`
- `run-arbw-n8n.yml`
- `run-arbw-n8n-comment.yml`

`.github/workflows/` は上記4ファイルのみとし、厳密な集合一致で回帰テストする。PoCのランタイムコードと `poc/scripts/` は履歴としてそのまま保持する。削除した11本のWorkflowを読み込んでいた旧テストは削除し、PoCコードの単体テストや独立した証跡契約テストは残す。

本変更はGitHub上の旧Actions実行エントリポイントのみを整理する。`run-arbw-n8n.yml`、`run_arbw_workflow.py`、`parse_arbw_comment.py`、`deploy_arbw_n8n.py` と本番n8nには変更を加えない。マージとActionsの手動実行は実施しない。
