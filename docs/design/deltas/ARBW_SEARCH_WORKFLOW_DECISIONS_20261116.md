# WF-SEARCH-01 製造設計判断（2026-11-16）

帰属：**設計側判断（2026-11-16）**。正本は Workflow 詳細設計 04_SRCHノード、Interface 06〜08、Data SQL-09・DCON-07/08/15。本書の S1〜S9 と2026-11-16の後続訂正だけが上書き事項。それ以外の変更を認めない。

| ID | 設計側判断（2026-11-16） |
| --- | --- |
| S1 | CFG-11 IF05_TIMEOUT_MS は1500ms、CFG-12 retry=0、NFR-PERF-01 は2000ms以下の目標。MEAS-06実測で見直す |
| S2 | CFG-16 IF04_INTERNAL_TIMEOUT_MS は未設定。外部公開前に設計側が実測から決める |
| S3 | 単一呼出元の Header Auth Credential「ARBW / Search Caller」（httpHeaderAuth）の Header Name=Authorization／Header Value=Bearer形式のCredential値 のみで認証。Webhookと確認用HTTP Requestで同じCredentialを参照。Codeでdigest比較しない。認証失敗はn8n標準403、IERR-01/02応答の例外としevent_logに記録しない。秘密はn8n Credentialsのみ、GitHub Secretは増やさない |
| S4 | POST /v1/knowledge/search。到達可能なのは luna 127.0.0.1:5678 のみ。TLS、Interface09、Platform、外部公開は範囲外。非POSTのn8n標準応答を405の代替として許容 |
| S5 | MODEL_SELECTION と「ARBW / Voyage」Credential、syncと同じEmbedding API endpointを共有。input_type=query、1024次元。ACTIVE condition の provider/model/revision/dimensions を照合し、不一致・外部エラー・timeout・429/5xx・応答不正はIERR-07（503） |
| S6 | SQL-09は単一SELECT/単一snapshot。MATERIALIZED CTEで公開中・現世代・非抑止・ACTIVEのみを抽出後、HNSWは使わずexact cosine検索。距離、wp_post_id、chunk_index 順に LIMIT LEAST(limit,5) |
| S7 | 応答 article_id はwp_post_id文字列。scoreと内部DB article_idは非返却。複数サイト同一IDはurlで識別。site_idは追加しない。部分結果は返さない |
| S8 | db_search接続は「ARBW / Postgres Search」。db_search LOGINとパスワード設定はオーナーの初回作業。migration追加なし |
| S9 | 成功はND-SRCH-010→009、失敗はND-SRCH-012→013。必ず応答後にevent_logへ1行追記。execution_id=NULL、request_id、function_id=STAT-03、safe_detailはstatus/result_count/duration_ms/error_idだけ。query/vector/content/token禁止。記録失敗は応答に影響させず二重応答しない |

## 2026-11-16 追記（設計側判断）

以前の「ARBW_SEARCH_TOKEN をGitHub Secretへ登録」案を撤回。**GitHub Secretを新設しない**。手動検証専用の `wf_search_check_manual.json` は既存の ARBW / Run Webhook で起動、POST時に検索用と同じ「ARBW / Search Caller」を使用し、contentを応答・artifactに含めない。runbookのオーナー初回作業はdb_searchのLOGIN/パスワード設定と、Credential「ARBW / Postgres Search」「ARBW / Search Caller」の登録に限定する。

### B1補足（設計側判断・2026-11-16）

検索Webhookは `rawBody` を使わず、n8nがJSONとして解析した `json.body` を要求検証へ渡す。JSON構文が不正な要求については、n8nの標準応答を IERR-03 の代替として許容する。rawBodyバイナリの保存・復号は行わない。

## 公開・計測ゲート

外部へのHTTP公開、TLS、CFG-16決定は別の設計側承認まで禁止。n8nはlocalhostのみ。配備/実行/DB操作は本PRでは行わない。
## 設計側判断（2026-11-17）— K1〜K6：search-check デッドロック解消

事象：PR #134マージ後の Actions Run **44005742423**（query=サンプル）で、`Call knowledge search` が `timeout of 12000ms exceeded`（約12075ms）で失敗した。共有n8nの `N8N_CONCURRENCY_PRODUCTION_LIMIT=1` により、search-checkのproduction実行中に同じn8nの検索production Webhookを同期HTTP呼出しすると、検索側が実行枠の解放を待つデッドロックになる。

| ID | 設計側判断（2026-11-17） | 実装対応 |
| --- | --- | --- |
| K1 | search-checkはn8n Workflowを使わない。luna runnerからlocalhostの `/webhook/v1/knowledge/search` に直接POST | `run_arbw_workflow.py: direct_search_check` |
| K2 | 呼出しごとに `secrets.token_urlsafe(48)` を生成し、`ARBW / Search Caller`（`httpHeaderAuth`、名前一意）の `Authorization: Bearer` 値をn8n API PATCH。成功した場合にのみPOST。トークンを出力・保存しない | `N8n` + `choose_header_named`、`PATCH /credentials/{id}` |
| K3 | JSON本文はqueryのみ。Content-Type=application/json、X-Request-IDに新規UUID、timeout=10秒 | runner直接POST |
| K4 | `arbw-run-result` はHTTP status、request_id、result_count、rank/article_id/chunk_index/url/title、duration_ms、失敗時に最大200文字のマスク済みerrorのみ。query、content、score、トークン禁止。200以外、0件はexit 1 | allowlist形式のartifact、非成功時は固定エラーコード |
| K5 | deploy対象からsearch-checkを除外し、`wf_search_check_manual.json` を削除。n8nに残る `ARBW \| Search check (manual only)` は非公開化するが削除しない。Actionsのworkflow選択肢とquery入力は保持 | `deploy_arbw_n8n.py: unpublish_legacy_search_check`、旧JSON削除 |
| K6 | 上記の理由・変更をこの差分に明記する | 本節 |

制約：GitHub Secret新設なし。syncの既存Scheduleと実行経路は維持する。CIテストは認証更新・直接POST・失敗時の安全なartifact・旧Workflow非公開をモックで検証し、実機・Actionsを起動しない。

従来の2026-11-16設計における「Search Callerをn8n内部の確認用HTTP Requestと共有する」部分はK1〜K5で上書きする。検索Webhook自体の認証と検索SQL/モデル設定は変更しない。
