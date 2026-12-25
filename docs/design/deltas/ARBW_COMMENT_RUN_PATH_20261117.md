# ARBW コメント起動による n8n Workflow 実行経路

帰属：**設計側判断（2026-11-17）**。対象はC1〜C7のみ。既存のrunner、Webhook nonce照合、成果物の安全性、ASFNPS禁止帯は変更しない。

| 判断 | 仕様 | 実装 |
| --- | --- | --- |
| C1 | issue／PRのコメント作成時だけ起動。default branch（main）の定義のみが動作する | `.github/workflows/run-arbw-n8n-comment.yml` の `issue_comment: types: [created]` |
| C2 | author_association=OWNER、投稿者login=repository_owner、規定コマンド完全一致、queryはsearch-checkだけ。migrateは拒否 | `validate-comment` jobのifと`manufacturing/deploy/parse_arbw_comment.py` |
| C3 | 本文はenvでPythonへ受け渡し、`python3 -I`で解析。runスクリプト内にコメント本文を展開しない | `ARBW_COMMENT_BODY`環境変数、`parse_arbw_comment.py` |
| C4 | 手動・コメントで同一のn8n実行処理を使用。runner、nonce、禁止帯、artifact維持 | `run-arbw-n8n.yml`の`workflow_call`と`workflow_dispatch`。実行は`run_arbw_workflow.py`を共有 |
| C5 | 実行競合は既存の`arbw-n8n-run`グループに直列化。キャンセルなし | 呼び出される`run-arbw-n8n.yml`の`concurrency`（caller側には同名のconcurrencyを重複定義しない） |
| C6 | 受付時eyesリアクション、実行完了後、同一issue／PRに結果1件。既存マスク済みartifactを再マスクして転記 | `validate-comment`、`reply` job、`manufacturing/deploy/report_arbw_comment.py` |
| C7 | 必要権限のみ | コメント起動Workflowの`permissions`: `contents: read`, `issues: write`, `pull-requests: write`, `actions: read` |

## 利用方法

IssueまたはPRにオーナーのGitHubアカウントで次のいずれかをコメントする。

```text
/arbw-run sync
/arbw-run search-check 釣りのコツ
```

**embedding-eval は N1（PR #137）で廃止**。

`/arbw-run migrate`は禁止。search-check以外へのquery付与は禁止。queryは1〜200文字、コメント本文は前後の空白除去後の完全一致とし、前後空白除去後も本文途中に改行が残る場合は拒否する。無効な指示や非オーナー投稿は実行せず、リアクションも結果返信もしない。

受付コメントには👀リアクションが付く。結果は`Workflow`、`success/failure`、GitHub Actionsの実行URL、および`arbw-run-result.json`の安全化された内容として同じスレッドに1コメントで届く。失敗時のsync診断`failures`を保持する。禁止帯で拒否された理由もartifactから報告する。秘匿フィールドや認証ヘッダは返信せず、トークン形式の値を再マスクする。

## 運用上の境界

- GitHub Actionsのコメントトリガーはmainに配置されたWorkflow定義だけを利用し、PRブランチのコードを実行しない。
- 旧`workflow_dispatch`は維持し、コメント側の入力は共有`workflow_call`へ渡す。コメントからmigrationを実行できる経路は設けない。
- Secretsは既存の`N8N_ARBW_API_KEY`および`ARBW_RUN_WEBHOOK_TOKEN`だけを再利用する。結果返信に使う`github.token`はGitHub自動付与トークン。
- 新Workflowの手動実行、実機配備、Schedule変更、migration、candidate_limitの変更、PRのマージを実装PRでは行わない。
