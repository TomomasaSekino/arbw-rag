# WBS-DATA-01 製造差分：正式DDL、Run終了ガード、権限モデル

状態：**実装・CI検証対象の設計差分。元の承認済み詳細設計Excelは未変更。人間の設計差分承認、本番適用承認とは別。**

## 検証する設計入力

- `docs/design/detailed/ARBW_DetailedDesign_Data.xlsx`：02_物理化、03_テーブル一覧、04〜07の全12テーブルの物理列、08_制約、09_Transaction、13_DDL（DDL-00〜09）
- `docs/design/detailed/ARBW_DetailedDesign_Platform.xlsx`：05_Role（`db_owner`/`db_migrator`/`db_sync`/`db_search`/`db_monitor`/`db_backup`）、07_migration gate
- [Issue #79](https://github.com/TomomasaSekino/ARBW/issues/79)：PR #78で加わった`arbw.finish_sync_run_guarded`の設計・権限・migrationへの反映
- 制約：本番`EMBEDDING_DIMENSION`未採択（DOPEN-01／IOPEN-01）。PoC値1024を流用しない

## 実装した構造

`manufacturing/migrations/001_initial_schema.sql.in` は **CREATE-only** 初期構築SQLテンプレート。

- 設計の12テーブル：`article`、`article_state`、`search_suppression`、`generation`、`generation_metadata`、`generation_work`、`chunk`、`embedding_condition`、`chunk_embedding`、`sync_run`、`event_log`、`article_lock`
- 既存参照の循環は、最後に`article.current_generation_id`へDEFERRABLE FKを追加
- 検索抑止、作業世代一意、ACTIVE条件一意、chunk offset、ST/PH/PUB、run各件数のCHECK・UNIQUE・FK、およびHNSW cosine indexを定義
- 運用メタデータの`arbw.schema_migration`（**業務テーブル12件には数えない追加テーブル**）：テンプレート／run終了関数／明示次元のSHA-256を記録
- 管理監視用`arbw.monitor_health`（**追加view**）：安全な件数のみ。本文、chunk text、vector、titleを公開しない
- PR #78の`arbw.finish_sync_run_guarded`関数を、正式DDL後・権限確定前にmigrationへ組込み。追加関数はData 13_DDL仕様（DDL-01〜09）に記載がないため、**正式設計差分のHuman承認を要する**
- スキーマとオブジェクトは`db_owner`所有。適用主体`db_migrator`以外は初回migrationを開始できない。アプリケーションロールにはDDL/CREATE権限なし
- `db_sync`へ業務DMLと関数EXECUTEのみ、`db_search`へ検索対象SELECTとsafe event_log INSERTのみ、`db_monitor`はmonitor viewのみ、`db_backup`へ専用readを許可。関数のデフォルトPUBLIC EXECUTEは明示REVOKE

## CIと製造上の重要な制限

`render_initial_schema.py`は承認次元を**必須引数**として受け取ってSQLを出力するだけで、DB接続・適用はしない。CIで指定する`3`は**ベクトル型・index作成を試験する合成値**であり、本番の採択値ではない。未指定、先頭0、負値、SQL断片、HNSW `vector`索引上限超えの入力は拒否する。

CIは隔離したPostgreSQL 16 + pgvector serviceを使い、初期migrationを適用した本物の12テーブルに既存SQLと試験を通す。従来の`manufacturing/tests/test_sync_run_lock_postgres.py`にあった**簡略スキーマを使用しない**。適用するDB・ロールはCI内の一時環境のみである。

## 設計差分として継続追跡する未決事項

1. **正式Data／Platform詳細設計反映**：追加関数（引数、戻り値、READ COMMITTEDでの直列化）、`schema_migration`、`monitor_health`、実装権限を原本Excelへどう組み込むか。Human承認前に元Excelを変更しない
2. **本番DB bootstrap**：`public.vector` extensionは適用前に所有者側で作成し、版の互換性を判定する。migrationは未導入extensionの自動作成・superuser権限付与を行わない
3. **Platform 07 Gate**：既存DBなら24時間以内の検証可能なbackup、初回なら初期構築判定／既存業務データ不在、採用済みPostgreSQL/pgvectorバージョン、検索停止、migrator接続、advisory lock、dimension三者一致の各証跡が必要
4. **backup運用**：Platform 05が想定する`db_backup`向け`record_backup_event` SECURITY DEFINER関数・限定されたDBロック権限は、本PRでは**未実装**。不明な関数の権限昇格は作らない
5. **機能と運用Gate**：NOPEN-02のIF-01 timeout/retry/stdout上限、残余CFG、n8nのND-SYNC-008以降、SSH/DB本番Credential、Article lockの必須finally相当の解放、バックアップ/restore検証、性能・セキュリティ合格が完了するまではワークフローを`active=false`のままとする

**この変更だけをもってWBS-DATA-01の本番移行・データベース接続・正式設計承認を完了と判定しない。**


## 製造差分 0002：記事単位の安全な候補処理（WF-SYNC-01）

本工程で追加した `arbw.process_sync_candidate_lifecycle(uuid, bigint, text)` はData詳細設計13_DDLの新規関数である。**承認済みExcelを暗黙に変更したものではない**。Issue #79と本差分文書で設計反映・Human承認を追跡する。

- **実行責務**：n8nの1件ずつのLoopから、SQLパラメータで候補のrun ID・記事ID・差分型を受領。実行中runに限定し、Data SQL-01同等のarticle/state原子作成、競合時のappend-only safe event、own token一致のロック解放を1 PostgreSQL statement内で保証
- **戻り値**：`UNCHANGED`（更新不要）、`SKIPPED`（他owner競合）、`DEFERRED`（IF-02未実装のため変更未着手）、`EMPTY`（空inventory）、`ERROR`（上流失敗）以外を成功のように扱わない
- **トランザクション**：PL/pgSQL EXCEPTIONは同一関数の変更をrollbackし、解放失敗でも取得済みロックや記事初期行が残らない。n8nノード間にはtokenを渡さない。本文・Vector・Credentialを関数へ渡さない
- **権限**：SECURITY INVOKER、PUBLIC EXECUTEをREVOKE、`db_sync`のみにEXECUTEを付与。DDL作成・変更はmigrationのみ
- **migration**：`manufacturing/migrations/002_candidate_lifecycle.sql.in`から`render_candidate_lifecycle.py`が生成するSHA記録付きtransactional migration。適用前に`db_migrator`、migration 0001の存在、advisory lock、未適用であることを必須検証する。単体SQLを本番へ手動実行する方式にはしない。Platform 07の他Gateと運用手順は継続未完了
- **初期制約**：IF-02、TX-03〜11、公開・抑止が未完成のため変更候補はDEFERREDとなり、完成品の同期・本番有効化を意味しない

この追加関数についても正式Data／Platform詳細設計ExcelとDDL-08の承認差分、DB role別の最低限の権限、後続migrationへのdefault privileges非継承を追跡する。

## 製造差分 0003：IF-02の保持ロックとTX-04作業世代

PR #82のWP-CLI取得を拡張し、**coreだけでなくURL・taxonomyも二重観測**する。2度取得したURLと正規化済みterm集合が不一致なら成功として返さない。ただし原子的なWordPress DB snapshotは保証しておらず、ABA等の残余リスクと、更新時刻が変わらないmetadataの継続検出（定期監査・checksum採用）が未決定である。

`arbw.begin_if02_article(uuid,bigint)`：実行中runの行ロックを確認して記事単位の持続ロックを取得し、owner tokenを発行。競合はowner tokenを返さずSKIPPED、safe eventを追記。`arbw.heartbeat_if02_article(uuid,bigint,uuid)`：所有者・RUNNING状態の一致のみheartbeat。`arbw.finish_if02_article(uuid,bigint,uuid,text,jsonb)`：所有ロックを排他確認してから、検証済みIF-02 payloadを**非公開のgeneration作業領域（Data TX-04）**へatomic保存し、Data TX-04どおり記事状態をST-02/PH-2へ遷移させ、owner token一致で解放。公開世代・検索抑止は変えない。IF-02取得失敗やout_of_scopeは抑止を伴わずERROR／DEFERREDとして解放。既存open generationの上書きは禁止。

これら3関数はData詳細設計に未記載の追加オブジェクトであり、migration `003_if02_long_lifecycle`で導入する。関数は`SECURITY INVOKER`、PUBLICからのEXECUTEを禁止し、`db_sync`にのみ許可する。適用は`db_migrator`によるversion 0001/0002導入後、SHA記録付きtransactional SQLとする。本番適用・原本設計Excelへの反映は未実施。**設計差分へのHuman承認を要する**。

長時間SSH中のlock保持とheartbeat運用をn8n実機へ結線した状態ではない。通信失敗後に正常解放不能ならlockが残るため、強制停止を含む安全な回収条件、heartbeat間隔・SSH timeout/lock wait timeout、2接続の競合時にSKIPPEDか待機かの扱い、本番監視を後続で完遂する。自動lock奪取はしない。DEFERRED/UNCHANGED件数の安全な永続化、WP-03/07不存在分類の矛盾、JSON envelopeの追加項目は既存Issue #79の未解決事項として残す。

## 製造差分 0004：TX-03再開・TX-05原子的チャンク確定

`arbw.resume_if02_generation(uuid,bigint,jsonb)`：Data TX-03／Workflow ND-SYNC-037/038/041の再実装。**最新IF-02で検証したsnapshotを必須**とし、記事ID／相関ID、保存済みのopen generationに紐づくmetadataとwork、本文のSHA-256、source_snapshot、保存済みURL・taxonomy・UTC日時を一件ずつ再照合する。保存済み値と最新WPが一つでも違えば、古いgenerationを使わずfail-closedする。PH-2でのopen generation 0件/複数は不整合として拒否。ST-04で前実行が終了した場合、TX-03 TR-09（ST-04→05）／TR-10（ST-05→02）を同一DB transactionで実行。ST-05もPH-2条件でST-02へ戻し、実行中runに所有者を付け替える。`ST-02`は**同一実行内のみ**再開可能にして、STALLED_THRESHOLD未採択の他runが勝手に回収しない。

`arbw.commit_tx05_chunks(uuid,bigint,uuid,bigint,text,jsonb)`：Workflow TR-05/Data TX-05のDB契約。owner一致／ST-02/PH-2／open generationの保持を必須とし、normalized text（外部で生成したもの）の文字数・SHA-256、index 0..N-1で欠落しないchunk集合、文字位置とチャンク本文の一致／境界／末尾被覆を検証。**全chunk／normalized_count/hash／expected_chunk_count／PH-3へ移行を1transactionで確定**。失敗時は全変更をrollbackしてPH-2を保持。チャンク生成設定`CHUNK_SIZE/OVERLAP`は未承認のため本関数内で採択しない。本番へのn8n結線は設定採択後。

`arbw.fail_owned_work_article(uuid,bigint,uuid,text)`：Data TR-08。RUNNING run＋owner token＋ST-02/PH-n条件で失敗を`ST-04`、失敗phase、固定`ERR-xx`へ記録してlock解放を同一transactionで処理する。次回復旧は既存世代の保持内容検証の後、失敗PHに沿って行う。本文や秘密・owner tokenのsafe event漏洩を禁止する。

3関数は正式Data詳細設計の新規実装オブジェクトであり、正式Excelの採用済み設計を暗黙に変更したものではない。versioned migration `004_verified_resume_tx05`は既存0003先行、migrator role・advisory lock・source SHA記録、重複適用拒否。PUBLIC EXECUTE禁止、db_sync限定EXECUTE、SECURITY INVOKERを保証する。HumanによるData/Platform設計差分承認、本番DB migration、ロールバック手順、n8n実機E2Eは未完了。

**残余と安全境界**：既存PR #83が既に残した他run ST-02/PH-2は無条件に復旧しない。STALLED_THRESHOLD設定／operator確認／旧ownerのrun・heartbeatの確証が無い状態でTR-14を実装しない。ST-04/PH-3またはPH-4の保持データ復元は別工程であり、本0004はPH-2専用。TX-05でPH-3に進めてもEmbeddingが未実装なので公開成功とは判定しない。meta-only変更のIF-01検出漏れとWP原子性の残余リスクも継続追跡する。
