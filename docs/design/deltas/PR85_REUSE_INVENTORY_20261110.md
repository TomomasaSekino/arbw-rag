# PR #85資産再利用棚卸し（2026-11-12 共有n8n全工程方式へ再判定）

2026-11-10のA/B/C/D区分とPR #92の「workerへPython移植」は**旧方針**。2026-11-12のオーナー決定で、WordPress取得・チャンク・Embedding・DB保存を**すべて共有n8n上で実行**する。PR #85のHEAD `53aebcc`に実在する資産を確認したが、**実機n8n 2.35.7で再検証するまで再利用確定ではない**。当時の45ノードWorkflowをそのままマージ・本番活性化しない。以下は新しい再利用判定の正本とする。

## A. 正本mainへ移植済み（そのまま維持）
| 資産 | 扱い |
|---|---|
| `manufacturing/migrations/005_tx05_hardening.sql.in`〜`009_safe_candidate_failure.sql.in`、対応する`render_*.py` | PR #94でmainへ移植済み。再コピー不要。関数名は維持し、記事を特定する関数には account_id を加える（2026-11-13、呼び出し元が存在しないため） |
| `manufacturing/sql/sync_install_tx05_hardening.sql`、`sync_install_tx06_embeddings.sql`、`sync_install_tx07_publication.sql`、`sync_install_tx08_tx09_exclusion.sql`、`sync_install_safe_candidate_failure.sql` | n8nのPostgresノードからパラメータ化して呼ぶ。DB権限は用途別ロール・n8n Credentialに集約 |
| `test_tx05_hardening_postgres.py`、`test_tx06_embeddings_postgres.py`、`test_tx07_publication_postgres.py`、`test_tx08_tx09_exclusion_postgres.py`、`test_safe_candidate_failure_postgres.py`、`test_safe_failure_0009_upgrade.py` | PR #94で移植済み。D3の既知不具合テスト`test_current_owner_can_fail_inherited_st02_after_tx11_successor`はstrict xfailで未修正 |

## B. 共有n8n向けのコード／SQL契約として再利用候補（#85の実ファイル確認）
| 資産 | 具体的な再利用範囲と手直し |
|---|---|
| `manufacturing/n8n/prepare_tx05_chunks.js`、`prepare_tx05_input.js`、`approved_tx05_settings.js`、`test_tx05_chunker_js.py` | Unicode code pointのoffset、チャンク境界と原文検証。**lunaの`N8N_BLOCK_ENV_ACCESS_IN_NODE=true`を前提に、Codeノードで`$env`／`require`を使わず依存ライブラリなしJSとして再構成**。pairedItem・設定/HTML処理をn8n 2.35.7で再照合 |
| `prepare_ollama_embed.js`、`validate_ollama_embeddings.js`、`check_ollama_identity.js`、`prepare_tx06_request.js`、`validate_tx06_response.js`、`approved_tx06_settings.js` | Ollamaモデル識別・digest/1024次元/finite値・件数一致を再利用候補とする。kuro-pc Ollama／外部Embedding APIの応答差分、モデル次元・pgvector索引・検索SQLの互換性を再確認。既存チャンクから新ベクトルを別世代に再生成できる設計とする |
| `wf_rest_read_common.js`、`wf_rest_read_005.js`、`wf_rest_read_019.js`、`wf_rest_read_041.js`、`apply_rest_read.py`、`test_wf_rest_read.py` | 旧資産の無認証RESTと一覧／詳細取得を再利用候補にする。BR-09の公開`post`・`publish`、初回全件・通常増分・削除用全ページ照合を区別。**非秘密サイト一覧＋共通HTTP Requestノード1つ**。URLはサイト一覧のbase URLに`/wp-json/wp/v2/posts`を足して組み立てる。HTTP Requestは`authentication: none`、`method: GET`。WordPress Credential・秘密ファイルは使わない |
| `if02_request.js`、`check_if02_begin.js`、`validate_if02_snapshot.js`、`check_if02_finish.js`、`guard_if02_heartbeat.js`、`prepare_if02_finish.js`、`if02_no_lock.js`、`normalize_if02_terminal.js` | owner token/取得snapshot/IF02開始・終了の検査をCodeノードで再利用候補にする。旧SSHを参照する契約・分岐はRESTへ改訂 |
| `check_tx03_claim.js`、`check_tx05_chunks.js`、`check_tx05_commit.js`、`check_tx06_commit.js`、`check_tx06_result.js`、`check_tx07_publish.js`、`check_tx07_snapshot.js`、`check_tx08_suppression.js`、`check_tx09_finalization.js`、`assert_finalized.js`、`summarize_candidates.js`、`normalize_*.js` | 既存SQL関数呼出後の型/結果/エラールートを検査するCode資産。各ノードの名前参照とitem lineageは新Workflowへ接続し直す |
| `wf_sync43_code_033.js`、`test_wf_sync43_error_phase.py`、`capture_candidate_failure.js` | ERR分類と未知段階fail closed。元の物理ノード番号に依存するため段階IDを再マッピング |
| `manufacturing/sql/n8n_begin_if02_article.sql`、`n8n_commit_tx05_chunks.sql`、`n8n_commit_tx06_embeddings.sql`、`n8n_publish_tx07_verified.sql`、`n8n_tx08_suppress_out_of_scope.sql`、`n8n_tx09_finalize_out_of_scope.sql`、`n8n_reconcile_if02_generation.sql`、`n8n_record_candidate_failure.sql`、`n8n_heartbeat_if02_article.sql`等の`n8n_*.sql` | Postgresノードから0005〜0009の関数を呼ぶSQL断片として再利用候補。旧パラメータ・account境界・権限を照合して採否決定。実SQLはmainの関数を正とする |

## C. n8nグラフ・テストは雛形／検査資料（現物をそのまま配備しない）
| 資産 | 判断 |
|---|---|
| `test_wf_sync41_physical_design.py`、`test_wf_sync43_executable_graph.py`、`test_wf_sync43_resume_binding_js.py`、`test_wf_sync43_switch_nodes.py`、`test_wf_sync45_*.py`、`test_wf_sync01_graph_safety.py`、`test_n8n_item_lineage.py`、`test_wf_rest_read.py` | Codeノード/ゲート/配線の既存検査シナリオの参考。旧物理ノード番号とSSH依存を修正するまで旧テスト結果を新設計のPASSとしない。**本PRでは新テストを追加しない** |
| `arbw_import_production.json`、`arbw_import_test.json` | 他Workflowの旧雛形。新WF-SYNC-01へ自動結合しない |

## D. 再利用しないもの（旧VM/SSH・旧サービス専用）
- `manufacturing/deploy/deploy_wp_cli_adapters.sh`、`bind_verified_wp_paths.sh`、`bootstrap_arbw_postgres.sh`、`apply_wf_sync45_migrations.sh`、`stage_wf_sync45_inactive.sh`等`manufacturing/deploy/*.sh`、`manufacturing/n8n/stage_inactive_on_luna.sh`、旧Lima専用CI/workflow：共有n8n・macOSネイティブDBへの直接投入は禁止。安全な配備手順は別途作成・レビューする。
- `manufacturing/migrations/010_*`〜`014_*`、`manufacturing/sql/sync_install_43_*.sql`：そのまま新DBへ移さない。DB状態遷移、TX11/12の条件など**設計上の不変条件**だけを後継migrationへ反映する。既存migration番号の上書き禁止。

## E. マルチサイト／後続の工程
- **PR #85/#88の要件引継ぎ**：BR-10（マルチアカウント）、BR-11（WordPress非侵襲）、FR-10、FR-11を**#88へ引き継ぐ**。FR-12「アカウント別認証」は**削除**する。BR-09の公開記事は無認証GETで取得し、アカウント別のWordPress認証情報を持たないため。
- **#88の受け入れ条件**：サイト別にDBへ登録された公開記事の件数が、同じサイトのWordPress REST APIの`X-WP-Total`（公開`post`／`publish`）と一致すること。2026-11-12確認値は`site-a.example`70件＋`site-b.example`198件＝**合計268件**。旧DBの`article`表581行（Draft #85の候補、うち580件エラー）を公開記事数として使わない。

- 競合する`015_arbw_import_accounts.sql`と`015_public_multi_account_import.sql`は一本化する。後者の`arbw.account`、`account_id`、`(account_id,wp_post_id)`一意制約のDDLは参考にするが、旧`account_id=1`固定や`import_public_article`のarticle_lock迂回は不採用。`finish_public_import`による未取得記事の誤抑止も避ける。
- PR #88の「サイト追加＝DBの登録だけ」という要件は、**秘密情報を含まないサイト一覧への登録だけで共通GETノードが新サイトを取得する**構成に合わせて改訂する。サイトごとにWordPress CredentialやHTTP Requestノードは増やさない。本PRでは正式要件・XLSXを改変しない。
- **WordPress取得に認証情報は使用しない**。SHAMANの`wordpressApi` Credentialを共用せず、ARBW用WordPress Credential・秘密ファイルも新設しない。BR-09の公開通常投稿だけを、秘密情報のない固定サイト一覧と単一HTTP Requestノード（`authentication: none`、`method: GET`）で取得する。DB・外部Embedding APIの秘密値はn8n Credentialsに一元管理し、`.env`・環境変数・スクリプト・Workflow JSON・GitHub・ログには残さない。Codeでは`$env`・`require`を使わない。
- 実装順：①PR #85の無認証REST資産を公開記事GET・共通1ノード・固定サイト一覧方式へ改訂 ②DB 0015サイト分離とTX11後継D3修正 ③n8n Postgresで0005〜0009を呼出 ④**n8n実行データで手動1記事の工程別時間を計測** ⑤**01:00開始で07:30前に確実に終わる1実行の記事数上限**を実測から設定 ⑥初回全件をオーナー指定時刻に手動取得し、承認後に01:00 JSTの増分同期を活性化。
- D3の`test_current_owner_can_fail_inherited_st02_after_tx11_successor`は未修正のstrict xfail。回帰がPASSするまでは**n8nの本番同期を禁止**。PR #85のクローズ・他PRのマージはオーナー判断。

この棚卸しはGitHubでPR #85のファイルの存在と主要Code本文を読んだ結果であり、新方式の実行テストや時間計測は行っていない。前回の「C＝n8n資産を一括破棄」は撤回する。
