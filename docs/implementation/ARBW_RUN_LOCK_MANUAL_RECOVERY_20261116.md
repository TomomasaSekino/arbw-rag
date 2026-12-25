# ARBW sync_run / article_lock の管理者手動回収（2026-11-16）

参照設計：`docs/design/deltas/ARBW_WORKFLOW_DESIGN_RECONCILIATION_20261116.md` §2.1 R4、§5-11（LOCK-08／ERR-10）。**初期リリースは STALLED_THRESHOLD 未設定、heartbeat自動復旧なし、自動ロック奪取なし。**

本書は操作手順であり**実行済み報告ではない**。以下のSQLは担当管理者が異常原因と再実行の停止状態を承認した後、`db_owner`相当の管理権限で、記事本文やAPI秘密を取り扱わず実行する。runbook公開・PR作成のみでDBへ変更を加えない。

## 1. 前提／停止判定

1. n8nの該当executionが**終了済みで再開見込みなし**であることを実行履歴で確認する。実行中・不明なら中断する。共有n8n全体の同時実行数1でも、それだけで異常終了は証明できない。
2. 対象runのexecution_idとサイト、記事の ST/PH、既存lockの`owner_execution_id`／`owner_token`を照合する。本文、世代の本文、embedding、認証情報は表示しない。
3. 回収するrunと各lockは**管理者が1件ずつ承認**する。別runや別tokenのロックには触らない。公開世代・検索抑止は一切変更しない。

## 2. 読取り専用の確認SQL

```sql
-- 対象RUN_UUIDを明示した後に実行する。日時・終了状況も照合。
SELECT execution_id,trigger_type,mode,result_code,started_at,ended_at,
       target_count,error_count
FROM arbw.sync_run
WHERE execution_id = '<RUN_UUID>'::uuid;

SELECT l.article_id,a.wp_post_id,l.owner_execution_id,l.owner_token,
       l.acquired_at,l.heartbeat_at,
       s.state_code,s.phase_code,s.failed_phase_code,s.last_execution_id
FROM arbw.article_lock AS l
JOIN arbw.article AS a ON a.article_id=l.article_id
JOIN arbw.article_state AS s ON s.article_id=a.article_id
WHERE l.owner_execution_id='<RUN_UUID>'::uuid
ORDER BY l.article_id;

SELECT article_id,state_code,phase_code,failed_phase_code,last_execution_id
FROM arbw.article_state
WHERE last_execution_id='<RUN_UUID>'::uuid ORDER BY article_id;
```

`owner_token` は回収の一致検証だけに利用する。不必要にDiscord・PR・issue・CIログへ貼らない。

## 3. RUNNING中のST-02記事をST-04へ安全確定する（記事ごと）

**必ずrunがRUNNINGの間に実行する。** lockだけを直接DELETEしてもST-02が残り、以降の実行が永久にDEFERREDとなる。生DELETEは使用しない。所有run、account_id、wp_post_id、ST/PHを§2で確認し、各記事の回収を個別承認する。ロックがなくPH-2/PH-3で停止した記事も対象。すでに別のrunが所有している場合は操作を停止する。

| 直近の停止phase | stage | error_id |
|---|---|---|
| PH-1 | IF-02 | ERR-03 |
| PH-2 | TX-05 | ERR-05 |
| PH-3 | TX-06 | ERR-06 |
| PH-4 | TX-07 | ERR-07 |

`arbw.record_safe_candidate_failure(execution_id, account_id, wp_post_id, stage, error_id)` は既存migration 0011のDB関数。所有lockがあればST-04への遷移と解放を原子的に行い、lockがなく同一runのST-02であればST-04へ遷移する。safe event_logも関数が記録する。記事本文・Credential・Vectorは出力しない。

```sql
BEGIN;
SET LOCAL ROLE db_owner;

-- まず対象RUNNING runおよびST/PH・所属サイトを確認する。
SELECT execution_id,result_code,ended_at
FROM arbw.sync_run
WHERE execution_id='<RUN_UUID>'::uuid
  AND result_code='RUNNING' AND ended_at IS NULL FOR SHARE;
-- 0行ならROLLBACK。

SELECT a.account_id,a.wp_post_id,s.state_code,s.phase_code,
       s.last_execution_id,l.owner_execution_id,l.owner_token
FROM arbw.article AS a
JOIN arbw.article_state AS s ON s.article_id=a.article_id
LEFT JOIN arbw.article_lock AS l ON l.article_id=a.article_id
WHERE a.account_id=<ACCOUNT_ID> AND a.wp_post_id=<WP_POST_ID>
FOR UPDATE OF s;
-- ST-02、last_execution_id=RUN_UUID、lockがある場合は
-- owner_execution_id=RUN_UUIDであることを照合。
-- 他owner・状態違い・PH不明・行なしはROLLBACK。

-- phaseに対応したstage/error_idを上表から指定する。
SELECT article_id,outcome_code,event_id
FROM arbw.record_safe_candidate_failure(
    '<RUN_UUID>'::uuid,<ACCOUNT_ID>,<WP_POST_ID>,
    '<STAGE>','<ERROR_ID>'
);
-- outcome_code=ERRORを1行確認。0行/例外/異なる結果ならROLLBACK。

SELECT s.state_code,s.phase_code,s.failed_phase_code,s.last_execution_id,
       l.owner_execution_id
FROM arbw.article AS a
JOIN arbw.article_state AS s ON s.article_id=a.article_id
LEFT JOIN arbw.article_lock AS l ON l.article_id=a.article_id
WHERE a.account_id=<ACCOUNT_ID> AND a.wp_post_id=<WP_POST_ID>;
-- ST-04・failed_phase_code=処理前phase・対象runのlock消滅を確認。
-- 結果が合わなければROLLBACK。
COMMIT;
```

複数記事の場合は§3を**1記事ずつ**行い、対象runがRUNNINGのまま次の記事へ進む。runのFAILURE終端は**すべての中断記事のST-04確定後**に§4で行う。別runのlock、公開世代、検索抑止は変更しない。

## 4. runのFAILURE終端

**対象runの中断記事を§3でST-04へ安全確定し、同runのlockが0件であること**、n8n executionが終了済みであることを再確認する。

```sql
BEGIN;
SET LOCAL ROLE db_owner;
SELECT execution_id,result_code FROM arbw.sync_run
WHERE execution_id='<RUN_UUID>'::uuid
  AND result_code='RUNNING' AND ended_at IS NULL
FOR UPDATE;

-- 0行ならROLLBACK。残留lockも確認し、不明なlockがあれば停止。
SELECT article_id,owner_execution_id FROM arbw.article_lock
WHERE owner_execution_id='<RUN_UUID>'::uuid;

-- 管理者が対象件数を確認してから実行する。
SELECT execution_id,result_code FROM arbw.finish_sync_run_guarded(
  '<RUN_UUID>'::uuid,'FAILURE',0,0,0,1,0
);
-- FAILUREの行が1件返ったことを確認。0件ならROLLBACK。
INSERT INTO arbw.event_log(
  execution_id,article_id,component_code,function_id,event_code,
  result_code,stage,safe_detail
) VALUES (
  '<RUN_UUID>'::uuid,NULL,'CMP-06','ERR-10',
  'manual_run_finalized','ERROR','ADMIN','{}'::jsonb
);
COMMIT;
```

実績カウントの確定値があれば `finish_sync_run_guarded` に実測値を渡す。未確定のカウントを成功件数として推測しない。SQLが0行の場合は処理完了とみなさず**ROLLBACK**する。

## 5. 後続の確認

1. `arbw.sync_run` がFAILURE／ended_at非NULL、同run所有の `article_lock` が0件、対象記事がST-04であることを照会する。
2. `event_log` の `candidate_failed`（対象記事ごと）と `manual_run_finalized` を実行IDで確認する。
3. ST-04確定・旧公開世代維持を確認し、次回のnormalで`reconcile_if02_generation`による再取得を行う。**ST-02を放置したまま再実行しない**。

本手順は2026-11-16設計判断に沿う管理者回収に限定する。旧世代cleanup・heartbeat・stalled threshold導入は範囲外。
