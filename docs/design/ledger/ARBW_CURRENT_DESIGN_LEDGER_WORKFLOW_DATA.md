# ARBW 現行設計台帳 — Workflow / Data（2026-11-17）

**現行の設計 = Workflow xlsx v0.2・Data xlsx v0.1 ＋ 本台帳。台帳と delta が食い違う場合は、日付の新しい delta を優先する。**

対象：`docs/design/detailed/ARBW_DetailedDesign_Workflow.xlsx`／`ARBW_DetailedDesign_Data.xlsx`。xlsxそのものは変更しない。判定は2026-11-17のGitHub mainの設計delta・実装を基準とする。n8n実機・DBの稼働確認は設計側レビュー（issuecomment-6939567001）に記録された実行証跡を参照する。

**セル注記**：Workflowのxlsx欄は既存の `ARBW_WORKFLOW_DESIGN_RECONCILIATION_20261116.md` §3 に明示されたセル参照と差分判定を使用。元ブックのセル本文の逐語転記ではなく、**v0.2基準の要約**である。Dataブックは既存設計・migrationの契約を同じ形式で追記（新設migration行に既存セルを捏造しない）。原本セルの逐語照合はv0.3でxlsxへ統合するときに行う（設計側判断 2026-11-17）。

## Workflow — 変更・維持した設計ID

| xlsx/シート/ID | xlsx v0.2 の記載 | 現行（main と実機） | 根拠（delta の節、PR 番号） | 状態 |
| --- | --- | --- | --- | --- |
| Workflow / 01_設計方針!A7 / WDP-02 | 独立WF-SEARCH-01構成 | 検索本体Workflowを独立実装し、確認用search-checkはrunner直接呼出しに変更。 | SEARCH S1〜S9・K1〜K5／PR #134・#135 | 上書き済み |
| Workflow / 01_設計方針!A8 / WDP-03 | v0.2の設計方針（WDP/WDEC）契約（既存突合表§3参照） | Site Loopとは別の記事Loop必須 | RECONCILIATION §3・§2(a)／PR #122・#123 | 維持 |
| Workflow / 01_設計方針!A12 / WDP-07 | v0.2の設計方針（WDP/WDEC）契約（既存突合表§3参照） | 記事内全エラー出力・サイトrun FAILURE終端化。1320同様のRUNNING残留を0件 | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 01_設計方針!A13 / WDP-08 | 外部runtime config／設定注入を想定 | 外部runtime configを廃止し非機密値をdeployの単一`SYNC_CONFIG`から埋込、秘密はCredential。 | RECONCILIATION §2(f)／PR #122・#123 | 上書き済み |
| Workflow / 01_設計方針!A16 / WDP-11 | v0.2の設計方針（WDP/WDEC）契約（既存突合表§3参照） | mode=initialなし、空DBのnormalから初回GET | RECONCILIATION §3・§2(g)／PR #122・#123 | 維持 |
| Workflow / 01_設計方針!A18 / WDP-13 | v0.2の設計方針（WDP/WDEC）契約（既存突合表§3参照） | 1000/100、30s/0、120s/3回を設計側判断（2026-11-16）として採択 | RECONCILIATION §3・§2(c)/(d)/(e)／PR #122・#123 | 維持 |
| Workflow / 01_設計方針!A19 / WDEC-01 | SYNC起動構成（Schedule／Manual Trigger） | WF-SYNC-01はSchedule（`0 1 * * *`、`Asia/Tokyo`、`scheduled`）＋ Manual start ＋ Run Webhook（`/webhook/arbw-sync`）。Actions `run-arbw-n8n.yml` とオーナーコメント `/arbw-run sync` が手動経路。 | SYNC_TIME_WINDOW「Schedule 有効化」／COMMENT_RUN_PATH C1〜C7／PR #132・#133 | 上書き済み |
| Workflow / 01_設計方針!A20 / WDEC-02 | WF-SEARCH-01独立検索Workflowを設ける | WF-SEARCH-01（`ARBW \| Knowledge search`）は独立した検索本体として実装。search-check補助WFのみ廃止しrunner直送。 | SEARCH S3〜S9、K1〜K5／PR #134・#135 | 上書き済み |
| Workflow / 01_設計方針!A22 / WDEC-04 | PoC/Ollama Embedding API構成 | Voyage Embedding API採用、`timeout=120000ms`、最大3回／5000ms。 | RECONCILIATION §2(c)／PR #122・#137 | 上書き済み |
| Workflow / 01_設計方針!A23 / WDEC-05 | v0.2の設計方針（WDP/WDEC）契約（既存突合表§3参照） | Manual context | RECONCILIATION §3・§2(g)／PR #122・#123 | 維持 |
| Workflow / 01_設計方針!A24 / WDEC-06 | 1記事単位の反復 | 記事ごとのCandidate Loop（batch size 1）とサイト間Site Loopを維持。 | RECONCILIATION §2(a)／PR #123・#130 | 維持 |
| Workflow / 03_SYNCノード!A6 / ND-SYNC-001 | 毎日01:00のSchedule起動点（旧版は無効） | `Daily 01:00 JST` Schedule Triggerは有効、cron `0 1 * * *`、timezone `Asia/Tokyo`。 | SYNC_TIME_WINDOW「Schedule 有効化」／PR #132 | 上書き済み |
| Workflow / 03_SYNCノード!A7 / ND-SYNC-002 | Manual Triggerによる起動／mode指定 | 手動起動はManual Trigger／認証付き Run Webhook。`mode=normal`、コメント経由のsync起動にも対応。 | RECONCILIATION §2(g)／COMMENT_RUN_PATH C2〜C4／PR #133 | 上書き済み |
| Workflow / 03_SYNCノード!A8 / ND-SYNC-003 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | Site registry（site別execution_id）/ Manual context / Scheduled context | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 03_SYNCノード!A10 / ND-SYNC-005 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | Shared WP GET / Validate complete listing | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 03_SYNCノード!A11 / ND-SYNC-006 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | Read known articles → sync_known_articles.sql（account_id単位） | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 03_SYNCノード!A12 / ND-SYNC-007 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | Build candidates。候補上限と番兵を設ける | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 03_SYNCノード!A13 / ND-SYNC-008 | 記事のLoop Over Items、batch size 1 | Candidate Loopのbatch sizeは**1**で維持。1実行あたり全サイト合計 `candidate_limit=20` とする（別パラメータ）。 | RECONCILIATION §2(a)／SYNC_TIME_WINDOW「2026-11-17」／PR #130 | 維持 |
| Workflow / 03_SYNCノード!A14 / ND-SYNC-009 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | 原子性をDB統合CIで検証 | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 03_SYNCノード!A15 / ND-SYNC-010 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | 識別と排他取得が同一transaction、所有者競合時は無変更 | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 03_SYNCノード!A18 / ND-SYNC-013 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | 状態不一致は無変更のSKIPPED/ERROR。PR②連結＋DB CI | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 03_SYNCノード!A19 / ND-SYNC-014 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | 仮分類と最新DB状態の不一致を無変更で処理するCI | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 03_SYNCノード!A24 / ND-SYNC-019 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | Prepare shared article GET / Shared article GET / Parse article snapshot | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 03_SYNCノード!A27 / ND-SYNC-022 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | Build article chunks（後半）の定数をPR②で外部化 | RECONCILIATION §3・§2(d)/(f)／PR #122・#123 | 維持 |
| Workflow / 03_SYNCノード!A29 / ND-SYNC-024 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | Voyage API IF-03を120000ms、HTTP最大3回・5000ms間隔で呼び出す。 | RECONCILIATION §2(c)／PR #122・#123 | 上書き済み |
| Workflow / 03_SYNCノード!A33 / ND-SYNC-028 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | `Result *` はrun集計用。全6 outcomeのevent_log各1行CI、欠落は0013 | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 03_SYNCノード!A35 / ND-SYNC-030 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | 現行Summarize siteは候補ループ未接続。PR②で全候補終了後のみ集約 | RECONCILIATION §3・§2(a)／PR #122・#123 | 維持 |
| Workflow / 03_SYNCノード!A38 / ND-SYNC-033 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | 記事ループ全HTTP/Code/Postgresにエラー出力。サイト失敗はFAILURE終端化 | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 03_SYNCノード!A39 / ND-SYNC-034 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | 原子transactionと旧公開保持、全例外を分岐で収束させる | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 03_SYNCノード!A41 / ND-SYNC-036 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | UPDATED/EXCLUDED/SKIPPED/ERROR/EMPTY/DEFERRED各1行をCIで保証 | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 03_SYNCノード!A44 / ND-SYNC-039 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | 各outcome1行、二重記録・欠落をDB統合CIで検証 | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 03_SYNCノード!A45 / ND-SYNC-040 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | 旧世代DB cleanupは初期版で未実装。n8n不要Workflowのcleanupとは別。 | RECONCILIATION §2.1 R4／PR #122 | 維持 |
| Workflow / 03_SYNCノード!A46 / ND-SYNC-041 | v0.2の同期ノード（ND-SYNC）契約（既存突合表§3参照） | Request fresh article read / Shared article GET / Parse article snapshot（PH-3/4障害はR2でPH-1再取得に決定） | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 06_ノード間契約!A6 / CT-01 | v0.2のノード間データ契約（CT）契約（既存突合表§3参照） | Site registry / Start sync run：サイト固有execution_id・account_id | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 06_ノード間契約!A7 / CT-02 | v0.2のノード間データ契約（CT）契約（既存突合表§3参照） | Shared WP GET → Validate complete listing（公開RESTのInventoryItem） | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 06_ノード間契約!A8 / CT-03 | v0.2のノード間データ契約（CT）契約（既存突合表§3参照） | 差分不一致は状態変更なしSKIPPED/ERROR。連結テスト | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 06_ノード間契約!A10 / CT-05 | v0.2のノード間データ契約（CT）契約（既存突合表§3参照） | 行ロック下で再検証、race時無変更をDB CI確認 | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 06_ノード間契約!A11 / CT-06 | v0.2のノード間データ契約（CT）契約（既存突合表§3参照） | Parse article snapshot / Finish IF02 article | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 06_ノード間契約!A13 / CT-08 | v0.2のノード間データ契約（CT）契約（既存突合表§3参照） | Build article chunksのchunks[] | RECONCILIATION §3・§2(d)/(f)／PR #122・#123 | 維持 |
| Workflow / 06_ノード間契約!A15 / CT-10 | v0.2のノード間データ契約（CT）契約（既存突合表§3参照） | 全6 outcomeでevent_log各1行。必要な補完は0013 | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 07_状態更新順序!A18 / TR-13 | v0.2の状態遷移（TR）契約（既存突合表§3参照） | TX07正常commitで初めて抑止解除。上位Function TR-13は追従する前提 | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 08_異常処理!A6 / ERR-01 | v0.2の異常分類（ERR）契約（既存突合表§3参照） | Shared WP GET / Shared article GETのHTTP失敗をfail closed | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 08_異常処理!A7 / ERR-02 | v0.2の異常分類（ERR）契約（既存突合表§3参照） | WP-CLI実行失敗分類をREST取得異常に置換 | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 08_異常処理!A8 / ERR-03 | v0.2の異常分類（ERR）契約（既存突合表§3参照） | Mark article read failure / Record safe candidate failure：次回回収 | RECONCILIATION §3・§2(e)／PR #122・#123 | 維持 |
| Workflow / 08_異常処理!A10 / ERR-05 | v0.2の異常分類（ERR）契約（既存突合表§3参照） | Embedding API / Validate API embeddings / Mark TX06 failure | RECONCILIATION §3・§2(c)／PR #122・#123 | 維持 |
| Workflow / 08_異常処理!A12 / ERR-07 | v0.2の異常分類（ERR）契約（既存突合表§3参照） | 記事内全Postgres/HTTP/Codeエラー出力、サイト失敗はrunを閉じ次サイトへ | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 08_異常処理!A15 / ERR-10 | v0.2の異常分類（ERR）契約（既存突合表§3参照） | PR②runbook：RUNNING/lock/ST・PH照会→owner一致解除→FAILURE終端→event_log | RECONCILIATION §3・R4／PR #122・#123 | 維持 |
| Workflow / 08_異常処理!A16 / ERR-11 | v0.2の異常分類（ERR）契約（既存突合表§3参照） | 全失敗出力を接続。部分更新・RUNNING取り残しなしを連結CI | RECONCILIATION §3・R3／PR #122・#123 | 維持 |
| Workflow / 09_再実行・排他!A9 / LOCK-04 | ロックは記事の全工程中保持 | PH-2確定時にlock解放、`resume_if02_generation`でowner照合付き原子再取得。 | RECONCILIATION §2(b)／PR #122・#123 | 上書き済み |
| Workflow / 09_再実行・排他!A11 / LOCK-06 | stalled lockの条件付き回収 | CFG-14未設定につき自動奪取しない。 | RECONCILIATION §2.1 R4／PR #122 | 維持 |
| Workflow / 09_再実行・排他!A12 / LOCK-07 | heartbeat | CFG-14未設定中はheartbeat無効。 | RECONCILIATION §2.1 R4／PR #122 | 維持 |
| Workflow / 09_再実行・排他!A13 / LOCK-08 | 管理者によるロック回収 | 停止時に残るRUNNING/lockを管理者がowner照合付きSQLで回収。 | RECONCILIATION §2.1 R4／PR #123 | 維持 |
| Workflow / 09_再実行・排他!A14 / RTY-01 | stalled lockの条件付き再試行 | 通常の再実行候補判定を維持、滞留lockは手動 | RECONCILIATION §3・R4／PR #122・#123 | 維持 |
| Workflow / 09_再実行・排他!A17 / RTY-04 | v0.2のロック／再実行（LOCK/RTY）契約（既存突合表§3参照） | Codeの応答検証失敗にはretryしない | RECONCILIATION §3・§2(c)/(e)／PR #122・#123 | 維持 |
| Workflow / 10_設定・Secret!A6 / CFG-01 | v0.2の設定（CFG）契約（既存突合表§3参照） | Manual context / Site registry | RECONCILIATION §3・§2(g)／PR #122・#123 | 維持 |
| Workflow / 10_設定・Secret!A7 / CFG-02 | SYNC_BATCH_SIZE=1（反復バッチサイズ） | `sync_batch_size=1`（維持）、`candidate_limit=20`（全サイト合算、残件は翌日以降）。 | RECONCILIATION §2(a)／PR #130・#132 | 維持 |
| Workflow / 10_設定・Secret!A8 / CFG-03 | CHUNK_SIZEはDOPEN-01未採択 | `chunk_size=1000`文字。 | RECONCILIATION §2(d)／PR #122・#123 | 上書き済み |
| Workflow / 10_設定・Secret!A9 / CFG-04 | CHUNK_OVERLAPはDOPEN-01未採択 | `chunk_overlap=100`文字。 | RECONCILIATION §2(d)／PR #122・#123 | 上書き済み |
| Workflow / 10_設定・Secret!A10 / CFG-05 | IF-01 timeout未採択 | IF-01 `timeout=30000ms`。 | RECONCILIATION §2(e)／PR #122・#123 | 上書き済み |
| Workflow / 10_設定・Secret!A11 / CFG-06 | IF-01 retry未採択 | IF-01 `retry=0`。 | RECONCILIATION §2(e)／PR #122・#123 | 上書き済み |
| Workflow / 10_設定・Secret!A12 / CFG-07 | IF-02 timeout未採択 | IF-02 `timeout=30000ms`。 | RECONCILIATION §2(e)／PR #122・#123 | 上書き済み |
| Workflow / 10_設定・Secret!A13 / CFG-08 | IF-02 retry未採択 | IF-02 `retry=0`。 | RECONCILIATION §2(e)／PR #122・#123 | 上書き済み |
| Workflow / 10_設定・Secret!A14 / CFG-09 | IF-03のPoC timeout=1800ms | Voyage IF-03 `timeout=120000ms`。 | RECONCILIATION §2(c)／PR #122・#123 | 上書き済み |
| Workflow / 10_設定・Secret!A15 / CFG-10 | IF-03 retry回数・間隔は未採択 | IF-03 HTTPリトライは最大3回試行・5000ms間隔（応答の内容検証失敗は再試行しない）。 | RECONCILIATION §2(c)／PR #122・#123 | 上書き済み |
| Workflow / 10_設定・Secret!A19 / CFG-14 | STALLED_THRESHOLDは未設定 | 閾値は**未設定**。自動ロック奪取とheartbeatは行わない。 | RECONCILIATION §2.1 R4／PR #122 | 維持 |
| Workflow / 10_設定・Secret!A20 / CFG-15 | ACTIVE Embedding conditionの照合 | ACTIVE条件を参照。`MODEL_SELECTION`（Voyage `voyage-4-large`、1024次元）をdeploy時にCodeノードへ埋め込む。 | RECONCILIATION §2(f)／SEARCH S5／PR #122・#137 | 上書き済み |
| Workflow / 11_ログ・測定点!A6 / MEAS-01 | v0.2の計測・ログ（MEAS/LOG）契約（既存突合表§3参照） | Build candidates等の実行時刻。本文は記録禁止 | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 11_ログ・測定点!A7 / MEAS-02 | v0.2の計測・ログ（MEAS/LOG）契約（既存突合表§3参照） | Commit TX05 chunksの実行データ | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 11_ログ・測定点!A8 / MEAS-03 | v0.2の計測・ログ（MEAS/LOG）契約（既存突合表§3参照） | Commit TX06 embeddings / Publish TX07 verifiedの実行データ | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 11_ログ・測定点!A9 / MEAS-04 | v0.2の計測・ログ（MEAS/LOG）契約（既存突合表§3参照） | TX08 suppress out of scopeの実行データ | RECONCILIATION §3・Δ10/Δ12／PR #122・#123 | 上書き済み |
| Workflow / 11_ログ・測定点!A14 / LOG-01 | v0.2の計測・ログ（MEAS/LOG）契約（既存突合表§3参照） | `Result *`は集計用。6 outcomeそれぞれevent_log1行テスト | RECONCILIATION §3・R3／PR #122・#123 | 維持 |

## Workflow — 2026-11-16〜17 の後続deltaで改訂されたID・判断

| xlsx/シート/ID | xlsx v0.2 の記載 | 現行（main と実機） | 根拠（delta の節、PR 番号） | 状態 |
| --- | --- | --- | --- | --- |
| Workflow / 02_ワークフロー構成 / WF-SYNC-01 起動点 | Schedule＋Manual Trigger | Schedule有効（01:00 JST、Asia/Tokyo、scheduled）＋手動Manual Trigger＋認証済Run Webhook（Actions `run-arbw-n8n.yml`／`/arbw-run sync`）。Webhook path・idは維持。 | SYNC_TIME_WINDOW「Schedule 有効化」／COMMENT_RUN_PATH C1〜C7／PR #132・#133 | 上書き済み |
| Workflow / 02_ワークフロー構成 / WF-SEARCH-01 | 独立検索Workflow（補助確認経路は当初別n8n WF） | 検索本体は`ARBW \| Knowledge search`、`search-check`はn8n Workflowを廃止しluna runnerがlocalhostへ直接POST。 | SEARCH K1〜K5／PR #135 | 上書き済み |
| Workflow / 02_ワークフロー構成 / Embedding 5-model比較 | Voyage/OpenAI/Gemini等の比較Workflowを評価対象とする | 5モデル比較Workflowとdeploy・runner・コメント起動を廃止。`MODEL_SELECTION`はVoyage `voyage-4-large`、他のCredentialはn8n上で削除しない。 | N8N_CLEANUP N1／PR #137 | 上書き済み |
| Workflow / 04_SRCHノード / ND-SRCH-003 | トークンdigestの定数時間比較 | n8n Header Auth Credential `ARBW / Search Caller` に委譲。n8nでdigest比較しない。search-check毎にrunnerがトークンを生成しCredentialをPATCH更新。 | SEARCH S3・K2／PR #134・#135 | 上書き済み |
| Workflow / 04_SRCHノード / ND-SRCH-005 | IF-05 timeout=290ms（旧値） | 検索Embedding API timeout=1500ms、retry=0。 | SEARCH S1／PR #134 | 上書き済み |
| Workflow / 10_設定・Secret / CFG-11 | IF05_TIMEOUT_MS=290 | 1500ms（S1、性能目標2000ms以下は実測で見直し）。 | SEARCH S1／PR #134 | 上書き済み |
| Workflow / 10_設定・Secret / CFG-12 | IF-05 retry設定 | retry=0を採用。 | SEARCH S1／PR #134 | 上書き済み |
| Workflow / 10_設定・Secret / CFG-16 | IF04_INTERNAL_TIMEOUT_MSは未決定 | 未設定。外部公開前の実測と別途設計判断が必要。 | SEARCH S2／PR #134 | 維持 |
| Workflow / 時間窓ガード / D1 | Δ10 §B1は『実行中の残時間照合、記事ごとの禁止帯チェック、途中打切りは設けない』 | 候補ごとにDeadline gateを評価し、candidate_limitと独立した時間窓制御を採用。**オーナーによるPR #125マージでΔ10 §B1を上書き**。 | SYNC_TIME_WINDOW D1／PR #125 | 上書き済み |
| Workflow / 時間窓ガード / D2 | Δ10 §B1は記事ごとの禁止帯チェックを設けない | 次の07:20/12:20/19:20（JST）と手動開始+50分の早い方を期限とする。scheduledは次の禁止帯まで。 | SYNC_TIME_WINDOW D2／PR #125 | 上書き済み |
| Workflow / 時間窓ガード / D3 | Δ10 §B1は時間窓による見送りを設けない | `now+article_time_budget_ms > deadline` の候補は着手せずDEFERRED。等号許可。empty/ingress_failed例外。 | SYNC_TIME_WINDOW D3／PR #125 | 上書き済み |
| Workflow / 時間窓ガード / D4 | Δ10 §B1ではDEFERRED時刻イベントを想定しない | 各見送り候補に安全なevent_logを1件記録し、Result deferred経由で集計。 | SYNC_TIME_WINDOW D4／PR #125 | 上書き済み |
| Workflow / 時間窓ガード / D5 | Δ10 §B1では予算・手動上限・禁止帯設定なし | `article_time_budget_ms=600000`、manual上限3000000ms、07:20/12:20/19:20をSYNC_CONFIG管理。 | SYNC_TIME_WINDOW D5／PR #125・#130 | 上書き済み |
| Workflow / 時間窓ガード / D6 | 従来のCandidate dispatch→業務処理 | dispatch直後にDeadline gateを挿入。Deadline gate例外はSite failure、記事ループを維持。 | SYNC_TIME_WINDOW D6／PR #125 | 上書き済み |
| Workflow / search-check / K1〜K5 | n8n Search check Workflow内から検索本体を同期HTTP呼出し | n8n同時実行数1のデッドロックを解消。runner直接POST、認証Credentialを毎回ローテーション。旧補助WFは廃止。 | SEARCH K1〜K5／PR #135・#137 | 上書き済み |
| Workflow / n8n運用 / N2〜N3 | Syncの名前に(draft)を含み、評価用WF等を保持 | Sync正式名称へ同一idで改名。不要なARBW WFはバックアップ→unpublish→DELETEのone-shot。非ARBWは対象外。 | N8N_CLEANUP N2〜N3／PR #137 | 上書き済み |

## Data — 16〜18シートのmigration／SQL／権限追記

xlsxの旧行は初期DDL、SQL呼出し、権限契約（0001〜0009までの基礎契約）。以下の0010〜0014は**追記対象**であり、xlsx v0.2に行が存在すると仮定しない。各migrationの実体は `manufacturing/migrations/`、ロール境界は `db_migrator` が適用し `SET LOCAL ROLE db_owner` で関数等を定義、`db_sync` は許可された参照とEXECUTEだけを持つ契約。

| xlsx/シート/ID | xlsx v0.2 の記載 | 現行（main と実機） | 根拠（delta の節、PR 番号） | 状態 |
| --- | --- | --- | --- | --- |
| Data / 16_migration履歴 / 0010_tx11_successor | 0001〜0009までの履歴。0010_tx11_successorは追記対象 | TX11後継：ST-02の現ownerによる失敗確定とowner_token一致解放を修正。適用済み実機状態は未照会。 | PR #103（TX11後継） | 上書き済み |
| Data / 17_SQL契約 / 0010_tx11_successor | 当該後続関数・差分SQLは未記載 | TX11後継：ST-02の現ownerによる失敗確定とowner_token一致解放を修正。実体は`manufacturing/migrations/0010_*.sql.in`と対応render、DB SQL。 | PR #103（TX11後継） | 上書き済み |
| Data / 18_権限 / 0010_tx11_successor | 既存のdb_owner/db_migrator/db_sync最小権限を基本とする | `db_migrator`がversioned migrationを実行、`SET LOCAL ROLE db_owner`で適用。db_syncは規定された実行・参照のみ。実機grantは未照会。 | PR #103（TX11後継） | 上書き済み |
| Data / 16_migration履歴 / 0011_multi_site | 0001〜0009までの履歴。0011_multi_siteは追記対象 | siteId→account_id解決、(account_id,wp_post_id)一意識別・multi-site SQL。適用済み実機状態は未照会。 | Δ12「サイト識別とDDL境界」／PR #104 | 上書き済み |
| Data / 17_SQL契約 / 0011_multi_site | 当該後続関数・差分SQLは未記載 | siteId→account_id解決、(account_id,wp_post_id)一意識別・multi-site SQL。実体は`manufacturing/migrations/0011_*.sql.in`と対応render、DB SQL。 | Δ12「サイト識別とDDL境界」／PR #104 | 上書き済み |
| Data / 18_権限 / 0011_multi_site | 既存のdb_owner/db_migrator/db_sync最小権限を基本とする | `db_migrator`がversioned migrationを実行、`SET LOCAL ROLE db_owner`で適用。db_syncは規定された実行・参照のみ。実機grantは未照会。 | Δ12「サイト識別とDDL境界」／PR #104 | 上書き済み |
| Data / 16_migration履歴 / 0012_retry_public_list | 0001〜0009までの履歴。0012_retry_public_listは追記対象 | ST-04/05、PH-3/4の再取得・再生成、公開記事一覧からの削除／再対象化処理。適用済み実機状態は未照会。 | RECONCILIATION §2.1 R2／PR #105・#123 | 上書き済み |
| Data / 17_SQL契約 / 0012_retry_public_list | 当該後続関数・差分SQLは未記載 | ST-04/05、PH-3/4の再取得・再生成、公開記事一覧からの削除／再対象化処理。実体は`manufacturing/migrations/0012_*.sql.in`と対応render、DB SQL。 | RECONCILIATION §2.1 R2／PR #105・#123 | 上書き済み |
| Data / 18_権限 / 0012_retry_public_list | 既存のdb_owner/db_migrator/db_sync最小権限を基本とする | `db_migrator`がversioned migrationを実行、`SET LOCAL ROLE db_owner`で適用。db_syncは規定された実行・参照のみ。実機grantは未照会。 | RECONCILIATION §2.1 R2／PR #105・#123 | 上書き済み |
| Data / 16_migration履歴 / 0013_sync_outcome_events | 0001〜0009までの履歴。0013_sync_outcome_eventsは追記対象 | 欠落したERROR/EMPTY/DEFERREDの安全event_logを補完、6 outcome監査。適用済み実機状態は未照会。 | RECONCILIATION §5 R3／PR #123 | 上書き済み |
| Data / 17_SQL契約 / 0013_sync_outcome_events | 当該後続関数・差分SQLは未記載 | 欠落したERROR/EMPTY/DEFERREDの安全event_logを補完、6 outcome監査。実体は`manufacturing/migrations/0013_*.sql.in`と対応render、DB SQL。 | RECONCILIATION §5 R3／PR #123 | 上書き済み |
| Data / 18_権限 / 0013_sync_outcome_events | 既存のdb_owner/db_migrator/db_sync最小権限を基本とする | `db_migrator`がversioned migrationを実行、`SET LOCAL ROLE db_owner`で適用。db_syncは規定された実行・参照のみ。実機grantは未照会。 | RECONCILIATION §5 R3／PR #123 | 上書き済み |
| Data / 16_migration履歴 / 0014_tx06_condition_lock | 0001〜0009までの履歴。0014_tx06_condition_lockは追記対象 | `commit_tx06_embeddings`から`FOR SHARE OF ec`を除去。`db_sync`の`embedding_condition`はSELECTだけであり、row-lock取得権限を要求しない。追加GRANTなし。適用済み実機状態は未照会。 | PR #128（TX06権限修正） | 上書き済み |
| Data / 17_SQL契約 / 0014_tx06_condition_lock | 当該後続関数・差分SQLは未記載 | `commit_tx06_embeddings`から`FOR SHARE OF ec`を除去。`db_sync`の`embedding_condition`はSELECTだけであり、row-lock取得権限を要求しない。追加GRANTなし。実体は`manufacturing/migrations/0014_*.sql.in`と対応render、DB SQL。 | PR #128（TX06権限修正） | 上書き済み |
| Data / 18_権限 / 0014_tx06_condition_lock | 既存のdb_owner/db_migrator/db_sync最小権限を基本とする | `db_migrator`がversioned migrationを実行、`SET LOCAL ROLE db_owner`で適用。db_syncは規定された実行・参照のみ。特にembedding_conditionはSELECTのみ、FOR SHAREなし。実機grantは未照会。 | PR #128（TX06権限修正） | 上書き済み |

## 実機照合結果（確認済み）

| xlsx/シート/ID | xlsx v0.2 の記載 | 現行（main と実機） | 根拠（delta の節、PR 番号） | 状態 |
| --- | --- | --- | --- | --- |
| Workflow / WF-SYNC-01・WF-SEARCH-01 / 実機配備 | 旧Workflow定義 | n8n cleanup後はApply migrations（`3XLzIe49wllZ7vu9`）、Knowledge search（`Rpj9z0zHrRob51As`）、Multi-site public REST sync（`cDxgaCR7GiiNhLzY`、旧名から同一idで改名）の3本を維持。Embedding 5-modelとSearch checkは削除済み。ARBW以外の5本は未操作。Scheduleは毎日01:00 JST、有効、cron `0 1 * * *`、timezone `Asia/Tokyo` の配備検査を通過。search-checkはHTTP 200・5件・994ms。 | N8N_CLEANUP N2〜N3／PR #137／deploy run `44019084385` のartifact `arbw-n8n-cleanup` manifest、SYNC_TIME_WINDOW「Schedule 有効化」／PR #132／deploy run `44005510199`、SEARCH K1〜K5／Actions run `44008202267`（設計側レビュー issuecomment-6939567001） | 確認済み |
| Data / 16〜18 / 実機migration・権限 | 初期DDLと規定role | migration 0014はPR #128のone-shot migrateで適用成功。続くdb_syncによる269件のsyncは失敗0件（n8n実行1330〜1344）。TX06を含む関数のEXECUTEと権限修正の実機動作を確認。db_searchは2026-11-16にオーナーがSELECT可能・UPDATEはpermission deniedと確認。 | RECONCILIATION §2.1 R2/R3／PR #128／deploy run `43968624639`、n8n実行 `1330〜1344`、2026-11-16オーナー確認（設計側レビュー issuecomment-6939567001） | 確認済み |

## 根拠の優先順位

1. mainのxlsxを基準に、2026-11-10以降の承認済みdelta・PRのうち日付の新しい設計判断を優先する。
2. `ARBW_WORKFLOW_DESIGN_RECONCILIATION_20261116.md` §2・§2.1・§3・§5をWorkflow ID横断の索引とする。**同書の当時の『Schedule disabled』『candidate_limit=1』『検索未製造』等は後続PR #130・#132・#134・#135・#137で上書き**される。
3. 時間窓について、`ARBW_MACOS_NATIVE_PLATFORM_DESIGN_20261110.md` Δ10 §B1の『禁止帯チェック・途中打切りなし』は、**オーナーがマージしたPR #125の設計側判断 D1〜D6により明示上書き**される。PR #132はScheduleだけを有効化し、D1〜D6を維持する。
4. 書面上の設計と実機配備を混同しない。実機未照会を勝手に完了としない。
