# ARBW WF-SYNC-01 時間窓ガード設計差分（2026-11-16）

**D1〜D6 は `ARBW_MACOS_NATIVE_PLATFORM_DESIGN_20261110.md` §B1 の「禁止帯チェック・途中打切りは設けない」を上書きする。根拠：オーナーによる PR #125 のマージ（2026-11-16）。**

帰属：**設計側判断（2026-11-16）**。正本は `docs/design/detailed/ARBW_DetailedDesign_Workflow.xlsx` および `docs/design/deltas/ARBW_WORKFLOW_DESIGN_RECONCILIATION_20261116.md`。D1〜D6のみを変更し、未記載のND、ロック、公開、異常処理契約を変更しない。

| 判断 | 仕様 | 実装 |
| --- | --- | --- |
| D1 | `candidate_limit` と独立して記事開始の時間窓を判定。Candidate Loopはbatch size=1 | `Deadline gate`を候補ごとに実行。既存`Candidate Loop`は維持 |
| D2 | 次のJST禁止帯07:20/12:20/19:20と、manualの実行開始+50分の早い方を締め切りとする | `Site registry`がJST開始時刻を1回記録し全サイト共有。`Deadline gate`はLuxonの`DateTime`と`Asia/Tokyo`を使う |
| D3 | `now + article_time_budget_ms > deadline`なら記事を開始しない。等号は許可。empty/ingress_failedは例外 | `Deadline gate`が`route=deadline`を出力。記事状態・ロック・世代を変更する経路に進まない |
| D4 | 見送り候補1件につき安全な`event_log`を1件作成 | `Record deadline deferral`（Postgres）→`Result deferred`→`Candidate Loop`。記事結果DEFERREDにより既存SummarizeはPARTIAL_FAILURE |
| D5 | 暫定予算600,000ms、manual上限3,000,000ms、JST禁止帯配列 | `deploy_arbw_n8n.py`の`SYNC_CONFIG`で唯一管理。正数、0〜3,600,000ms未満、HH:mmと重複の検査 |
| D6 | 直前のCandidate dispatchからDeadline gateへ。新ノードのエラーはSite failure | 既存`Candidate route`にdeadline出力を追加。Candidate Loopは`$('Candidate Loop').all(1)[0]`で最新実行回を参照 |

## 判定とログの契約

- 判定時点は各候補の`Candidate dispatch`直後。すでに走っている記事を途中停止する機能ではない。
- `Site registry`の`execution_started_at_jst`は全サイト同一であり、manualにのみ上限時間を適用する。scheduledでは次の禁止帯だけが締め切りになる。
- 時刻が禁止帯の開始時刻に達していた場合、「次の禁止帯の開始」を採用する。時間窓の開始側で処理そのものを禁止する条件は追加しない。
- `Record deadline deferral`は、`execution_id=run`、`article_id=NULL`、`component_code='CMP-06'`、`function_id='STAT-03'`、`event_code='sync_deferred_deadline'`、`result_code='DEFERRED'`、`stage='SYNC'`、`safe_detail='{}'`を記録する。
- `Result deferred`は、DBがDEFERREDを返したことを確認してから`{wp_post_id, outcome_code:'DEFERRED'}`を返す。DB記録エラー時はSite failureへ送る。

## 不変条件・検証

`candidate_limit=1`、Schedule disabled → 2026-11-17 に candidate_limit=20（PR #130）、Schedule 有効（PR #132）へ変更。`MODEL_SELECTION`、migration、Credentials、既存のSite LoopとCandidate Loopの構造は変更しない。秘密情報は新設しない。

`manufacturing/tests/test_sync_deadline_gate.py`でJST計算、日付境界、50分上限、厳密な大小比較、番兵、連結経路、PARTIAL_FAILURE、エラー配線を検査する。`manufacturing/tests/test_sync_deadline_postgres.py`は使い捨てPostgreSQLで`SET ROLE db_sync`によるINSERT、1件のDEFERREDログ、article/article_state/article_lock/generationの不変を確認する。本番のActions、n8n、DBは操作しない。

## 設計側判断（2026-11-17）

candidate_limit=20。実測 1 件あたり約 20 秒。全件の取り込みが終わったら、Schedule 用の値を設計側が決め直す。

## 設計側判断（2026-11-17）：Schedule 有効化

- WF-SYNC-01 の Schedule Trigger を有効化し、毎日 **01:00 JST** に1回だけ実行する。cron は `0 1 * * *`、Workflow timezone は `Asia/Tokyo` を明示し、`trigger_type='scheduled'` とする。
- `candidate_limit=20`（全サイト合算）、`article_time_budget_ms=600000` を維持する。差分が20件を超える日の残件は翌日以降に繰り越す。根拠：2026-11-17 に269件取り込み完了、20件上限で14回、失敗0、約4秒/件。
- 時間窓ガードと07:20の締め切りは変更しない。
- 配備時は Schedule Trigger がちょうど1件、cron `0 1 * * *`、timezone `Asia/Tokyo` であることを検証し、相違時は配備を拒否する。
- **マージ = オーナーによる Schedule 有効化の承認**。PR時点では本番のScheduleを有効化しない。
