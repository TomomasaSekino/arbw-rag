# ARBW 製造（工程5）

ステータス：着手済み。2026-10-19のHuman明示承認により、PR #70（merge `c84393b`）を工程4→5の移行基準とする。

工程移行承認の記録：[PR #71 コメント 6264213153](https://github.com/TomomasaSekino/ARBW/pull/71#issuecomment-6264213153)。実装計画の `WBS-PLAN-01` のうち、設計入力・合成シナリオ・安全な証跡形式の静的確認を担当する。7観点の実機確認は未完了。

## 初回の製造作業

- `preflight.py`：設計5ブック・実装計画・合成シナリオ台帳の存在を確認する、読み取り専用のオフライン事前検証。
- `fixtures/cases.json`：`WF-SYNC-01`の正常／重複／rollback、および`WF-SEARCH-01`の正常／上流停止を識別する合成シナリオ台帳。記事本文・Query・Secret・ベクトルを含まない。
- `manufacturing/tests/test_preflight.py`：CIで契約・失敗時挙動・機微値非露出・checkout commit一致を検査。

実行例（GitHub Actions checkoutや、同等の検証環境でのみ）：

```sh
python manufacturing/preflight.py --repository . --catalog manufacturing/fixtures/cases.json --target-commit "$GITHUB_SHA"
```

この事前検証は `--target-commit` と検査対象checkoutのHEADを照合し、一致しない場合は失敗する。さらに、未コミットの変更・未追跡ファイルがあるcheckoutも失敗とし、証跡のcommitと検査内容の食い違いを防ぐ（`git status --porcelain --untracked-files=all` が空であること）。成功は**GitHub上の設計入力とfixture台帳の静的確認のみ**を意味する。Luna／Lima／n8n／WordPress／PostgreSQL／Embeddingの実機環境、認証、可視性、再実行・cleanup等の7観点は個別に実機検証し、未検証の間は`not_verified`と出力する。製造完了、総合テスト合格、本番配置承認を意味しない。

## WF-SYNC-01 IF-01インベントリ統合・差分候補分類（製造中）

承認済み **Interface詳細設計 v0.1** の03「WP-CLI実行契約」WP-02／WP-08と04「WP JSON」R6〜R13、および **Workflow詳細設計 v0.2** のND-SYNC-005／007／013／015／041を入力契約とする。PoCで採用したREST APIは、この本番用IF-01の取得方式ではない。

### 入力と取得方式の境界

- 本番の取得契約は **SSH上の固定スクリプト → WP-CLI → stdoutのUTF-8 JSON 1文書**。固定スクリプトは同一実行内で `wp post list --post_type=any --post_status=any --posts_per_page=-1 --orderby=ID --order=ASC --fields=ID,post_type,post_status,post_modified_gmt --format=json --quiet` を実行し、続いて `--post_status=trash` を明示した同条件の照会を行う。後者との重複はID単位で統合する。
- IF-01の受信文書は `request_id: UUID`、`complete: true`、`item_count: integer`、`items: array`。各項目は **`ID`（positive bigint）／`post_type`／`post_status`／`post_modified_gmt`**。時刻は **`YYYY-MM-DD HH:mm:ss`** をUTCとして変換する。本文・タイトル・URLを含まない。
- 初期実装は **1回のinventory取得（通常statusとtrashの2照会を含む）**。HTTPページ番号・ページヘッダー・REST分割を前提にしない。出力上限に達したときのページングは **IOPEN-03未決定**。出力切れ・片側コマンド失敗・全件性不明なら `complete=true` にせず同期全体停止。

### 候補の分類と設計ノードへの対応

`plan_sync` はND-SYNC-007に従いIF-01全記事と既知のARBW記事（`wp_post_id`、`baseline_exists`、`baseline_post_type`／`status`／`modified_at`、ST/PUB/PH）を**FULL OUTER**で突合し、記事ID順に1件1候補を返す。ND-SYNC-013と対応する差分・回収候補の分類は次のとおり。

| difference_type | 分類条件 | 後続の設計上の経路 |
|---|---|---|
| `complete_deleted` | 既知IDがWP一覧から消失、かつ削除済み除外が未確定 | ND-SYNC-015→016。理由を「完全削除」として抑止確定 |
| `existing_out_of_scope` | WPに現存するが **`post_type != post` または `post_status != publish`** | ND-SYNC-015→016。理由を「現存対象外」として抑止確定 |
| `upsert` | 新規／同期済み基準との差分／ST-06から再対象化／未処理 | ND-SYNC-018から新規取得・作業、公開確定はND-SYNC-027 |
| `resume_candidate` | WP inventoryがbaselineと同一でST-04/05 | ND-SYNC-037／041で**保持作業snapshotとの一致も再検証**。一致しなければPH-1から再取得し、無条件に再開しない |
| `in_progress` | 同一snapshotでST-02 | lock owner・heartbeat・閾値をND-SYNC-010で判定。無条件で奪取／再開しない |
| `unchanged` | ST-03/PUB-02で差分なし、またはST-06/PUB-03の既確定除外が差分なし | ND-SYNC-028へ。initial再実行でも無駄な処理をしない |

**分類は検索抑止や削除の実行ではない。** ND-SYNC-015でTX-08により理由付き抑止を先にcommitし、ND-SYNC-016でTX-09の状態確定を行うSQL・n8n実装は後続。公開記事が再び対象となる場合も旧検索抑止はND-SYNC-027の公開確定まで維持する。inventoryの2照会は原子的ではなく、trash→publishの競合では両方の一覧から欠落し得る。欠落候補は安全側に `complete_deleted` と分類し、lock・最新WP照合とND-SYNC-015のfail-closedな抑止処理へ送る。再開直前の照合はND-SYNC-041、古い本文からの公開は禁止する。

`tests/test_sync_normalization.py` はWP-CLIの2配列、IF-01単一文書、空白区切りUTC日時、投稿種別、重複・欠落、FULL OUTER、baseline一致・差分・再対象化、初期再実行、lock未決定の候補分類を合成入力で検証する。オフラインのCI合格はWordPress実機接続、WP-CLI出力上限、固定スクリプト／SSH権限、PostgreSQLのsuppressionトランザクション、n8n実行や性能・本番成立性の合格ではない。

## WF-SYNC-01：既知記事とIF-01の読み取り専用候補統合（ND-SYNC-006／007）

PR #74のWP-CLI IF-01取得結果と、Data詳細設計の`arbw.article`・`arbw.article_state`を接続する製造実装。**候補生成まで**を扱い、検索抑止・削除・公開・排他奪取・n8n本番稼働は実行しない。

- **`sql/sync_known_articles.sql`**：ND-SYNC-006の「全ARBW既知記事」専用の読み取りSQL。正常同期済みST-03/PUB-02、除外ST-06/PUB-03、失敗ST-04/05、ST-02を**状態によって除外しない**。`arbw.article`全件を`article_state`へ`LEFT JOIN`し、DBが返す全記事をJSONB配列に集約した**1行**と`known_item_count`を同一SQLで返す。空テーブルでも`[]`・`0`の1行を返す。state行欠落は失敗させ、黙って記事を脱落させない。`SQL-11`（失敗・滞留候補専用の回収SQL）とは別物。
- **`sync_candidate_bridge.py`**：ND-SYNC-005で検証済みのIF-01（`inventory`）と、上記SQLの1行（`known_snapshot`）を受け、PR #72の`normalize_snapshot`→`plan_sync`を実行する統合境界。欠落キー、DB全件数との不一致、同一WP IDまたはarticle IDの重複、状態欠落、不正timestamp、`complete != true`などは**全候補生成を拒否**する。
- **`bigint`保全**：DBの`article_id`と`wp_post_id`はSQL出力・候補JSON出力とも10進文字列とし、JavaScriptの`Number.MAX_SAFE_INTEGER`超過による丸めを回避する。IF-01の`items[].ID`はInterface 04に従いJSON integerであるため、n8nから中継する際は**SSH stdoutのJSONテキストを破壊せずに渡す**こと。JS側で数値化してから転送すると精度は復元できない。
- **入力・出力契約**：標準入力に`{"inventory": <IF-01-JSON-object-or-raw-string>, "known_snapshot": {"known_articles": [...], "known_item_count": "N"}, "mode": "normal|initial"}`の**単一JSON文書**を渡し、正常時はstdoutに`{"request_id", "mode", "candidate_count", "candidates"}`の単一JSON文書を返す。`candidates[].wp_post_id/article_id`は10進文字列（新規なら`article_id: null`）で、差分・理由・lock要否・最新WP再検証要否を含む。異常時はstdout空・非0終了と固定エラー分類のみ。
- **状態遷移の禁止**：`complete_deleted`は実削除指示ではない。IF-01は2回のWP-CLI取得による非原子的観測であるため、後続ND-SYNC-013／015／041で最新WP存在・種別・状態を再検証し、Tx-08で検索抑止を先に確定するまでは情報を消さない。ST-02については権限者によるstale lock判断が必要。現時点で全差分は安全な**候補**に過ぎない。
- **実機接続と未決定事項**：n8nのPostgresノードによるSQL発行、IF-01 SSHノードとの結線、配置先のPython実行権限、n8nへのデータ引き渡し方式、実PostgreSQLの型変換・DB権限、WP`--post_type=any`の取得範囲、IOPEN-02/03、NOPEN-02は実機未検証。今回の単体テストは**合成DB行での契約・結合テスト**であり、n8n稼働・DB実接続・本番成立性の証明ではない。`mode`は正しい値だけを受理し、PR #72の仕様どおり分類結果を現時点では変更しない。

実行契約の例（**合成データのみ**）：

```sh
python -m manufacturing.sync_candidate_bridge < synthetic-sync-bridge-input.json
```

## WF-SYNC-01：実行記録・記事作成・排他制御のDB契約（ND-SYNC-004／009〜012／029／031）

PR #76の候補生成後に必要な、承認済み**Data詳細設計 v0.1 SQL-01／02／03／13、TX-01／02／12**のSQLを追加した。今回のSQL実行は**隔離したCIのPostgreSQL 16のみ**であり、n8n本番やWordPress実機への接続は行わない。管理者による`main`マージも自動実行しない。

| 実装ファイル | 目的と成功条件 | 失敗・競合時 |
|---|---|---|
| `sql/sync_begin_run.sql` | `execution_id` UUID、trigger、modeからDATA-11のRUNNINGレコードを一度だけINSERT | 重複execution_idはエラー（無言で続行しない） |
| `sql/sync_ensure_article.sql` | `wp_post_id`に対応する`article`と`article_state`を**単一SQL statement**でatomic作成／既存ID取得し、`article_id::text`を返す（TX-01） | state作成失敗なら記事INSERTもrollback |
| `sql/sync_acquire_article_lock.sql` | 同一`article_id`で`INSERT ... ON CONFLICT DO NOTHING`、DB側`gen_random_uuid()`でowner token生成。結果1行で取得成功（TX-02） | 競合は0行で正常SKIP。**他ownerからの自動奪取なし** |
| `sql/sync_heartbeat_article_lock.sql` | `article_id`＋`owner_execution_id`＋`owner_token`が一致するときだけheartbeat更新（SQL-13） | 0行なら所有喪失。記事状態を書き換えず中止 |
| `sql/sync_release_article_lock.sql` | `article_id`＋`owner_token`一致でのみDELETE（SQL-03／TX-12） | 0行なら所有者不一致／取得なし。別ownerのlockを解放しない |
| `sql/sync_record_lock_skip.sql` | 競合skipのsafe eventを`event_log`に追加（STAT-03） | owner token・本文・資格情報を保存しない |
| `sql/sync_finish_run.sql` | RUNNINGの同一runを終了コード＋各集計値で一度だけ更新（ND-SYNC-031） | すでに終了済み、負数、結果コード不正なら0行 |

**すべてbind形式の`$1, $2, …`パラメータ**を使用し、n8nのテキスト連結SQLを禁止する。DBのbigint識別子はSELECTで10進テキスト化し、JS経由で丸めない。SQL-02のowner tokenはDBが発行するため、n8n側の非暗号学的乱数`Math.random`を排他トークンに利用しない。PostgreSQL 13以上の`gen_random_uuid()`の実在を環境Gateで確認し、採用環境・versionは仮決定しない。

`tests/test_sync_run_lock_postgres.py`は、Data詳細設計の`arbw.sync_run`、`article`、`article_state`、`article_lock`、`event_log`に相当する**合成スキーマ**を隔離PG上に構築し、SQLを変更せずPREPARE/EXECUTEで実行する。テストは記事とstateのatomic rollback、同一WP IDの冪等性、2 connection競合、owner違いのheartbeat/解放拒否、runの一度だけの終了、bigint precisionおよびskip eventの安全性を検証する。CIは`manufacturing-postgres-contract`ジョブを追加し、本番DBとは完全分離して実行する。ダミーDBのtrust認証はGitHub Actionsの一時サービスだけであり、本番の認証設定を推奨・変更するものではない。

**重要な未実装**：SQL群はまだn8nワークフロー本体に接続していない。ND-SYNC-008のbatch size 1 loop、ND-SYNC-011判定・ND-SYNC-029の全終了分岐・例外時解放、DATA-11終了集約、ND-SYNC-013以降の実WP再照合・TX-08/09検索抑止は後続の結線が必要。排他を取得したままの未完成ワークフローは稼働させない。既存PR #76のワークフローは無効状態を維持する。

**本番起動Gate**：前回レビューのCFG-05 `IF01_TIMEOUT_MS`、CFG-06 `IF01_RETRY_COUNT`、Interface WP-06 stdout size上限とIOPEN-03、さらにCFG-03/04/07/08/15の未決定値は承認・実測まで**BLOCKED**とする。ここでは数値を仮に設定しない。STALLED_THRESHOLD（CFG-14）が未設定の間はSQL-14による滞留lock自動奪取を実装・実行しない。

## WF-SYNC-01：実行終了とowner lockの競合防止（PR #77継続）

- `sql/sync_acquire_article_lock.sql` は、Data SQL-02の`article_lock`原子取得を維持したまま、所有`sync_run`が **RUNNINGかつ`ended_at IS NULL`** の場合だけ取得する。`sync_run`行を`FOR SHARE`でロックし、終了処理と直列化する。既存ownerから奪取しない（NOPEN-02滞留閾値は未採択）。
- 取得0行は**常に正常skipとは限らない**。新設`sql/sync_classify_lock_unavailable.sql`で`lock_busy`（正常な他owner競合）／`run_inactive`（実行終了・不存在：処理中止）／`unresolved`（状態判定不能：異常停止）を再照会し、`lock_busy`だけND-SYNC-012の`lock_skipped`を記録する。取得結果にowner tokenを混ぜない。
- `sql/sync_install_run_finalization_guard.sql` は**正式Data DDL-01/02/06適用後の追加関数**`arbw.finish_sync_run_guarded`。これは**正式DDL全体を作成するmigrationではない**。`sql/sync_finish_run.sql`はこの関数を使う（事前導入必須）。
- この終了関数はRUNNING行を`FOR UPDATE`でロックした**後の新しいREAD COMMITTEDスナップショット**で、そのrunに属する`article_lock`を調べる。成功`SUCCESS`および部分失敗`PARTIAL_FAILURE`ではロックが1件でも残っていれば**終了を拒否**し、0行を返す。解放済みの場合だけ終了する。並列の新規ロック取得は`FOR SHARE`でrun行に同時競合するため、同じrunが終了した後の取得を防ぐ。
- **`FAILURE`は例外**：ロック残存中でも異常終了を記録できる。残存lockは削除せず、管理者・運用の滞留回収対象として残す。これにより障害を正常終了に偽装しない。未承認の`STALLED_THRESHOLD`で自動ロック奪取しない。
- 実PostgreSQL 16の**別接続による競合試験**で、ロック挿入がトランザクションコミット待ちの間に終了が走る場合と、終了トランザクション待ちの間に取得が走る場合の双方を検証。後者では終了済み実行によるロック取得を拒否する。テストが用いるスキーマは依然としてData詳細設計の対象テーブルの**合成部分定義**であり、WBS-DATA-01の正式migration・実DB適用とは区別する。
- 本番有効化は従来どおり**BLOCKED**。`IF01_TIMEOUT_MS`／`IF01_RETRY_COUNT`／stdout上限（IOPEN-03）、CFG-03/04/07/08/15、実WP/DB/n8n Credentialなど未決定・未実測を仮値で埋めない。今回のSQL群はn8nワークフロー本体への結線が未実装であり、候補取得Workflowの`active=false`を維持する。

## WBS-DATA-01：正式12テーブルの初期DDL（PR #78以降の依存工程）

Data詳細設計のDDL-00〜09を`migrations/001_initial_schema.sql.in`で実装し、`migrations/render_initial_schema.py`に明示したEmbedding次元がある場合**だけ**SQLに展開する。CLIは**ファイル生成のみ**でDBには接続しない。CREATE-only初期移行なので既存ARBWスキーマへの上書き・自動upgradeはしない。現行n8nワークフロー`active=false`を維持する。

```sh
# 次元3はあくまでCI内の合成fixture。製品設定に流用しない。
python manufacturing/migrations/render_initial_schema.py \
  --embedding-dimension 3 --output /tmp/arbw-fixture-migration.sql
```

業務テーブル12件、定義されたCHECK/FK/unique、open generation/ACTIVE partial unique、vector cosine HNSW、run/event/lockを本番想定の物理型で作成する。運用専用`arbw.schema_migration`、機微項目を含まない件数view `arbw.monitor_health`、PR #78の`finish_sync_run_guarded`関数を追加する。これらの追加オブジェクトと権限モデルは[設計差分](../docs/design/deltas/WBS-DATA-01_initial_migration.md)・[Issue #79](https://github.com/TomomasaSekino/ARBW/issues/79)で正式承認を追跡する。設計Excelは未変更。

`manufacturing/tests/conftest.py`は独立PostgreSQL 16 + pgvector上に**このmigrationそのもの**を適用する。従来の簡略表定義は廃止し、`test_sync_run_lock_postgres.py`を正式DDL上で再実行する。`test_initial_schema_postgres.py`で12テーブル、索引、次元、制約、role権限、関数EXECUTEの許可・拒否を実DB確認する。CIで用いる次元3は正式値ではない。

**本番適用は禁止**：Platform 07のバックアップ／新規空DB証明、PostgreSQL/pgvector互換性、承認済みdimension、migrator role、migration advisory lock／SHA、検索停止、権限検査、後方復旧手順、Human承認が未完了。SQL生成だけではこれらの実行時Gateを満たさない。初期migration以降の変更は別途upgrade計画が必要。n8nへの記事ループ結線は本工程後に実施する。

## IF-02 → TX-04：URL・taxonomy変更検出／長期排他／非公開作業世代

**PostgreSQL側の長期排他API**：`sql/sync_install_if02_long_lifecycle.sql` に`arbw.begin_if02_article`、`arbw.heartbeat_if02_article`、`arbw.finish_if02_article`を実装。最初のSQL呼出しで所有実行がRUNNINGであることを確認してarticle/state作成とowner UUID/token付きの持続ロックを取得し、**SSHの間もDB行が残る**。別セッションの同一記事取得はownerを奪わず`SKIPPED`とsafe eventを追記（未コミットの競合では待機し得る）。heartbeatはrun/article/token一致かつRUNNING状態の場合のみ成功。終了時は同じowner/tokenを照合してから、結果に応じた後続処理とロック解放を**単一トランザクション**で実施する。ロックの所有権が失われた場合は処理を拒否する。外部の一方的なロック削除や未承認STALLED_THRESHOLDでの奪取はない。

**TX-04の非公開ステージング**：検証済み`in_scope`IF-02スナップショットだけを`generation`／`generation_metadata`／`generation_work`へ追加し、`article_state`をST-02/PH-2に進める（承認済みData TX-04：本文保存完了時の状態遷移）。SHA-256はPostgreSQLがraw_bodyから算出する。`article.current_generation_id`、既存公開世代、検索抑止テーブルには**一切変更を加えない**。既存open generationは上書きせず拒否。out_of_scopeは削除や抑止を確定せず`DEFERRED`、IF-02失敗は`ERROR`、どちらもownerロックだけ正しく解放する。IF-02不正文書・異常DBエラーで関数が失敗した場合は、その呼出しの変更だけrollbackし、**先に取得していた永続ロックは残る**。呼出し側はowner tokenでのfinally相当の解放か管理者による安全な回収を保証する必要がある。

`migrations/003_if02_long_lifecycle.sql.in`、`render_if02_lifecycle.py`はmigration 0001/0002の後に追加する、migratorロール限定・advisory lock・適用SHAと重複拒否を備えた**SQL生成のみ**の工程。CIでは正式DDL＋0002＋0003を隔離PostgreSQLに適用し、複数接続・所有者違い・heartbeat・ロック取得中のrun正常終了拒否・TX-04 stagedデータのDB保持・公開/抑止不変・不正snapshot rollback・ロール権限を検証する。**本番適用は未実施**。

## TX-03／TX-05：検証済み作業世代の再開とPH-3への原子的保存（PR #83後）

`migrations/004_verified_resume_tx05.sql.in`／`render_resume_tx05.py`は、**正式Data TX-03（処理着手・再開）とTX-05（全文チャンク保存）**の3つのSECURITY INVOKER DB関数を生成する。DBへ自動接続せず、versioned migrationは`db_migrator`、0003先行、advisory lock、重複適用禁止、SHA記録を検査し、`db_owner`として関数を登録する。Public EXECUTEはREVOKE、`db_sync`のみEXECUTE許可。

- **`arbw.resume_if02_generation(execution_id,wp_post_id,verified_if02_snapshot)`**：現在RUNNINGのrunへ所属する記事が`ST-02/PH-2`、かつ**同一実行内のステージ**なら、記事/state行を`FOR UPDATE`、runを`FOR SHARE`で直列化し、新しいowner tokenの持続article lockを取得する。状態が`ST-04/05`の場合は**失敗phaseがPH-2**、前実行が終了済み（または同一実行）という条件を加えて再開可能にする。外部runによるST-02の無条件回収／lock奪取は**禁止**：STALLED_THRESHOLD未採択時のTR-14自動回収に見なさない。
- **最新WP再照合を必須化**：入力はIF-02 PHP＋JSで検証した`request_id`、正しい`wp_post_id`、`in_scope`、記事payloadの厳密な4＋7キーJSON。対象記事について`open generation（0..1）`・`generation_metadata`・`generation_work`を検証し、保存済みraw_bodyのSHA-256をDBで再計算。**本文・タイトル・URL・更新日時・公開日・カテゴリ・タグ**が全て最新WP値と一致する場合だけ既存`generation_id`を再利用する。一箇所でも違えばtransactionはrollbackされ、本文は再利用／上書きせず、PH-1での新規取得手順が必要。PH-2なのに既存chunkあり、work不足、世代なしも拒否。
- 再開可能な`ST-04`はTX-03のTR-09 (`ST-04→ST-05`)とTR-10 (`ST-05→ST-02`)を同一DB transactionで実施。`phase_code=PH-2`を維持し、`last_execution_id`を新runへ更新。新世代は作らず、過去の生成結果を削除しない。`SKIPPED`は別実行のlock競合のみで、安全なappend-onlyイベント。
- **`arbw.commit_tx05_chunks(execution_id,article_id,owner_token,generation_id,normalized_text,chunks)`**：`ST-02/PH-2`のowner一致とopen generation＋work存在を確認し、密な0始まりindex、隙間のないオフセット、末尾完全被覆、原文の部分文字列一致、チャンクSHA-256を検証してから**全chunk＋normalized count/hash＋PH-3を1transactionでcommit**。不正なチャンク集合・一部失敗は全部rollbackしてPH-2とowner lockを維持し、成功時も**次段Embeddingへ渡すまでowner lockを保持する**。このDB関数はチャンク生成器ではなく、**CFG-03/04（CHUNK_SIZE/OVERLAP）を決めたり暗黙に採用しない**。CIの`abcde`/2chunkは合成fixture。
- **`arbw.fail_owned_work_article(execution_id,article_id,owner_token,ERR-xx)`**：後続処理が失敗した場合だけ、owner/実行中run/状態を照合し、Data TR-08どおり`ST-02→ST-04`、元のPHを`failed_phase_code`に残す。安全なERR識別子以外は受け取らず、owner token一致のlock解放を同じtransactionで実行する。次回のST-04再開を可能とし、TX-05失敗でも未公開作業世代・旧公開・search suppressionを勝手に消さない。
- 本番WordPressの再取得に同期成功と言ってはいけない。`ST-02/PH-2`で前runが終了済みの場合、閾値未承認のため他runによる自動回収は拒否する。**元PR #83で発生した過去のST-02未回収を本関数が自動的に修復するわけではない**。運用者承認の回収／滞留Gateを残す。

`tests/test_verified_resume_tx05_postgres.py`は隔離pgvector/PG16上でmigration 0001→0004を実際に適用し、最新WP snapshot一致で同一generation_id再開、他runがRUNNINGの間の回収拒否、異なるrunのST-02強制奪取拒否、2接続のowner lock競合、保存済みraw_bodyの改ざん拒否、TX-05の正常原子的保存・offset/本文破損時rollback・二重commit拒否、TR-08時の所有者一致解放、関数権限を検査する。

**本番稼働はまだBLOCKED**：n8n本体へのPH-2再開・WordPress最新IF-02確認・正規化・chunk生成・TX-05・heartbeat/owner-only finally解放は未結線。n8n実機E2E、IF02設定上限／retry、CFG-03/04、TR-14 STALLED_THRESHOLD、migration設計差分のHuman承認が必要。workのPH-3/4復元とEmbedding・公開は後続。workflow `active=false`、本番DB/WPに接続せず、手動マージはオーナーのみ。

## TX-03／TX-05：検証済みの保持世代再利用・PH-2→PH-3の原子的確定

`sql/sync_install_tx03_tx05.sql`で、`arbw.resume_if02_generation`、`arbw.commit_tx05_chunks`、`arbw.fail_owned_work_article`の3関数を追加し、`migrations/004_verified_resume_tx05.sql.in`（`render_resume_tx05.py`でdigest記録付きSQL生成）から正式Data DDLに追加する。**既存open generationを無条件に破棄・作り直ししない**。

- **TX-03／ND-SYNC-037/038/041**：RUNNINGの所有runとarticle/stateをロック。ST-02/PH-2は**同一runのみ**再開し、別runによる滞留奪取は未採択の`STALLED_THRESHOLD`を満たせないため拒否。ST-04/05のPH-2再開は元runの終端と保存済みfailed phaseを確認し、ST-04→ST-05→ST-02の正規遷移を単一transaction内で確定する。article_lockはDBで生成したowner tokenを保持。競合中は他owner tokenを返さずSKIPPED＋安全なappend-onlyログ。
- **最新WP再照合が必須**：引数`p_snapshot`は既存IF-02 PHP＋JS検証済みの`in_scope`形式に限定し、request_id／wp_post_id／scopeとarticle必須7項目を**NULL安全に全件照合**。元の`generation_work` SHA-256、snapshot中のWP ID・modified、`generation_metadata`のタイトル・URL・taxonomy・公開種別・status・UTC日時、raw_bodyがすべて現在のIF-02と一致した場合だけ**同じgeneration_id**を再利用。保持work不正・変更ありなら**既存世代を保持したまま再開拒否**し、未確認の古い本文から生成を進めない。変更時のPH-1への安全なやり直しは後続工程。
- **TX-05／TR-05**：独立して実装する正規化処理が生成した文字列と、採択済みCFG-03/04に従う0始まり連番chunkを受け取る。owner token、ST-02/PH-2、generation/open状態とraw-body hashを再検証。chunkのstart/end（UTF-8バイト位置ではなくPostgreSQL文字単位）・重なり・配列順・各text slice・全文coverageを検証し、**chunk全件＋normalized文字数／SHA-256／期待件数＋PH-3**を1 DB transactionで保存する。誤token／不完全chunk／重複呼出／不正geometryならPH-2にとどめ、部分chunkを残さない。**未決定のCHUNK_SIZE/OVERLAPをデフォルト採用しない**。
- **安全な所有者失敗確定**：`fail_owned_work_article`は現在のRUNNING run、所有者UUID/token、ST-02/PH-nを検証し、安全なERR-IDのみ受理。ST-04と失敗PHを同一transactionで記録し、**そのowner lockだけ**解放する。保存済みopen generationと公開baseline・検索抑止は維持する。n8n強制停止などで関数が実行されなければowner lockが残り、未決定のstalled閾値で自動解放しない。

`tests/test_verified_resume_tx05_postgres.py`は正式migration 0001〜0004を適用した隔離PG16＋pgvector上で、同一runでの再開、前run終端後のST-04/05再開、別DB接続でのowner競合、変更WP／欠落保持データ／誤snapshot／誤tokenの拒否、TX-05の全件commitと故障時rollback、append-only log、権限およびmigration SHAを検証する。テストの`abcde`と重複2字区間は合成fixtureであり、**本番chunk仕様ではない**。

**重要な本番Gate**：このPRはSQL関数と契約試験だけで、`WF-SYNC-01`のn8n取得→heartbeat→TX-03/04/05結線は未実装。`active=false`を維持。正規化、chunk settings、IF-02 timeout/retry/stdout上限、n8n実機の異常分岐・owner token廃棄と強制停止回収、stalled recoveryの採択、embedding／TX-06／公開TX-07／検索抑止の製造・本番接続などが完了するまでは本番起動不可。正式Data／Workflow／Platform詳細設計への追加関数とTX-03実装差分は人間の承認待ちとしてIssue #79で追跡する。

## 製造上の境界

- PoCと本番実装の設定・依存・認証は混同せず、BlogWriterおよび既存PoC実機を変更しない。
- Provider/model/dimension、chunking、retry/timeoutなど未採択値は確定・埋め込みしない。
- `docs/implementation/ARBW_ImplementationPlan_v0.1.xlsx`のWBSと詳細設計を参照し、WF-SYNC-01／WF-SEARCH-01のn8n本体・SQL・Workflow JSONは後続の製造工程で扱う。IF-01固定スクリプトと候補判定の純粋関数を、本番結合済みと混同しない。
- 実機・本番操作と機微データ取得はこのPRでは実施しない。
