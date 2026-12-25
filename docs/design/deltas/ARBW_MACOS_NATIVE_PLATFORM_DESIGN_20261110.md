# ARBW macOSネイティブ基盤・共有n8n全工程設計（2026-11-12 オーナー改訂）

状態：設計変更。**実装・本番適用・時間計測は未実施**。2026-11-10の外部Python worker/読取サービス案は撤回し、AD-009の2026-11-12決定を正とする。

## 確定した構成と境界
- luna（macOS 12.7.6、x86_64）の既存共有n8n（実機記録2.35.7）上で、WordPress公開済み通常投稿（BR-09：`post`／`publish`）を**認証なし・HTTPS REST GETのみ**で取得し、差分判定・チャンク分割・Embedding呼出／検証・DB反映・結果記録まで行う。外部Python worker、独立読取サービス、WordPress Credential・秘密ファイル、新規n8n VM/Dockerを作らない。旧45ノードWorkflowはそのまま活性化しない。
- PostgreSQL 16＋pgvectorはlunaのmacOSネイティブ別クラスタ（localhost専用ポート、非root OSユーザー、LaunchDaemon）とする。**Embeddingはlunaで起動することを必須としない。** kuro-pc上の既存Ollama（`qwen3-embedding:0.6b`インストール済みとのオーナー確認）をLAN経由で呼ぶか、外部Embedding APIを利用する。モデルの実際の稼働、疎通、応答形式・次元・モデル識別・有限値は選定後に確認する。lunaへのOllamaインストール／macOS12対応確認は選定した場合にのみ必要。
- **秘密情報はn8n Credentialsに集約する**。ただしWordPress公開記事GETには認証不要であり、SHAMANの`wordpressApi` CredentialもARBW用Credentialも**使わない**。Postgres Credentialは新DB構築後に設定し、外部Embedding API採用時はAPIキーをn8n Credentialへ登録する。秘密値を`.env`・環境変数・ソースコード・Codeノード・Workflow JSON・GitHub・実行ログ・計測テーブルに残さない。テストもn8nの専用Workflowで行う。
- **同じn8nへの誤配備防止**：GitHub確定SHA・更新対象ワークフローIDのallowlist照合、既存の全workflowバックアップ、差分外更新の拒否を維持する。SHAMAN・ASFNPSのワークフローを誤上書きしないためであり、Credential共用禁止ではない。

## B1 毎日01:00増分同期とASFNPS投稿帯の回避
- **通常実行は毎日01:00 JST（Asia/Tokyo）に1回**。共有n8nの`N8N_CONCURRENCY_PRODUCTION_LIMIT=1`とSHAMAN・ASFNPS設定は維持する。ASFNPS投稿の**07:30／12:30／19:30 JSTの前後はARBWを実行しない**。これまでの「禁止帯不要」の判断は撤回する。
- **1回の記事数上限は実測後に決める**。初回は手動で1記事だけGET／チャンク／Embedding／DBの処理時間をn8n実行データで計測する。**01:00に開始して07:30の禁止帯より前に確実に完了する件数**を上限とし、数値は実測前に決め打ちしない。初回全件取り込みの時刻はオーナーが選ぶ。自動活性化はD3修正・試験・上限確定・オーナー承認後。
- 実行中の残時間照合、記事ごとの禁止帯チェック、途中打切りの仕組みは設けない。→ 時間窓ガード（`ARBW_SYNC_TIME_WINDOW_20261116.md` D1〜D6、PR #125）で上書き。
- **初回全件取り込みは別の手動実行**。通常は前回成功同期点とWordPress更新情報の差分から新規・変更記事だけ本文取得、チャンク更新・Embedding生成を行う。同一日時境界・失敗時の同期点維持・冪等性を検証し、変更0件なら再Embedding0件とする。
- 削除・非公開化の確認のために全ページ一覧を照合する場合も、本文全件取得・全Embedding生成とは区別する。不完全な一覧取得や403／429／404では削除を確定しない。

## B2 無認証公開記事GETと単一HTTP Requestによるマルチサイト
- BR-09に基づき対象はWordPress REST APIの公開通常投稿`post`／`publish`のみ。HTTP Requestは`authentication: none`、`method: GET`で、WordPress Credential・秘密ファイルを使用しない。**2026-11-12の確認報告では`site-a.example`と`site-b.example`の両方で、無認証`GET /wp-json/wp/v2/posts?status=publish`がHTTP 200。** `X-WP-Total`はそれぞれ70件・198件で、当面の対象はこの2サイト。非公開・下書き・固定ページ・リビジョンは対象外。
- サイト一覧は秘密情報を含まない固定設定（`siteId`・base URL・`account_id`）とし、**全サイト共通のHTTP Requestノード1つ**で公開投稿を取得する。サイト追加は一覧への登録だけとし、取得ノードやCredentialを増やさない。`(account_id,wp_post_id)`でサイト帰属を分離する。PR #88の要件はこの方式へ後続改訂する。
- URLはサイト一覧のbase URLに`/wp-json/wp/v2/posts`を足して組み立てる。HTTP Requestは`authentication: none`、`method: GET`。
- 通常は更新日時等のメタデータによる差分検出を行い、変化した記事だけ本文を取得する。初回全件の全ページ照合、削除・非公開化確認、403／429等の失敗時に既存公開世代を保持する設計を維持する。公開記事一覧に出ないことだけで、失敗した一部ページを削除と判断しない。
- `N8N_BLOCK_ENV_ACCESS_IN_NODE=true`の根拠は**SHAMANの`CLAUDE.md`（`cce8914`）**であり、luna実機設定は**未確認**。Codeノードは`$env`・`require`に依存せず、チャンク分割は依存ライブラリなしJSとする。EmbeddingはHTTP Request、DBはPostgresノードからmigration 0005〜0009のSQL関数を呼ぶ。

## B3 データベースと保護条件
- #94でmainへ移したmigration 0005〜0009の関数（TX05〜09、候補失敗・IF02関連）を**n8n Postgresノード**からパラメータ化して呼ぶ。関数名は維持し、記事を特定する関数には account_id を加える（2026-11-13、呼び出し元が存在しないため）。`execution_id`（UUID）と`owner_token`（UUID）はDB管理の同期run/記事ロックに紐付け、n8n実行IDをUUIDとしてそのまま転用するとは限らない。
- 記事別`ST-xx`／`PH-x`状態、lease、所有者照合、heartbeat、冪等性、候補の重複防止、旧世代保持、失敗の原子処理とTX12での解放は継続。キューはスケジュール跨ぎの残件管理が必要ならDBで実装する。外部worker用`sync_job`や`db_ingress`を本決定の必須構成としない。Postgres Credentialのロールは実際に呼び出す関数に必要な権限だけとする。
- **kuro-pcが停止している間に01:00の実行が当たり、Embeddingに失敗した場合は、記事を失敗として確定して旧世代を保持し、同期の基準点を進めず翌日の実行で再処理する。**
- **D3の既知不具合は未修正**：0001〜0009では旧実行が`ST-02`で残した記事を現所有者がfailed確定できず、`ARBW_SAFE_FAILURE_STATE_NOT_OWNED`が起きる。後継TX11で修正し、PR #94の`test_current_owner_can_fail_inherited_st02_after_tx11_successor`をstrict xfailから回帰PASSにするまで**ARBWを本番活性化しない**。他所有者を奪わない`test_owned_if02_st02_from_different_execution_is_not_stolen`も維持。
- macOSネイティブPostgreSQLは専用の非root OSユーザー（仮称`_arbw_pg`、確定は実機照合）、個別LaunchDaemon、専用localhostポート、データ0700を用いる。DB管理作業のsudoはオーナー承認後。Embeddingはkuro-pcの既存Ollamaまたは外部APIを利用でき、luna側のEmbeddingサービス用OSユーザーやLaunchDaemonを必須としない。

## B4 Embedding試験・時間計測・切替
- **Embedding比較試験はn8n上のinactiveなテスト専用Workflow**で行い、外部APIキーはn8n Credentialでのみ保持する。既存のチャンクを入力し、ローカルOllamaと候補APIの応答形、次元、検索品質、処理時間を同じ日本語検索課題で比較する。トークン数・料金は実記事の計測値から算出し、根拠のない100記事×3,000トークン等を固定前提にしない。採用モデルは試験後に決定する。
- モデル変更時は**既存チャンクからEmbeddingだけを新検索世代へ再生成**する。モデルID・次元・索引・検索SQLを整合させ、旧世代で検索を継続しつつ新ベクトルを検証してから一括切替する。異なるモデルのベクトルを同じ検索世代へ混在させない。必要なDB構造変更は後続migrationで設計する。
- **最初の1記事の工程別計測はn8nの実行データを用いる**（WordPress_GET／CHUNK／EMBEDDING／DB_COMMITのノード開始時刻・実行時間）。最初から専用DB計測テーブルを作らず、**継続して記録する必要が生じたときだけ専用テーブルを設計する**。最初の実測前に所要時間・性能達成を主張しない。
- n8n 2.35.7で、**無認証の公開記事GET・固定サイト一覧・共通HTTP Request 1ノード**をinactiveで確認する。`$env`／`require`に依存しないCode、Embedding HTTP、Postgres Credential、01:00 JSTのSchedule Triggerと記事数上限を確認する。1記事取得→DB反映→検索、差分0件なら再Embedding0件を実測。SHAMAN/ASFNPSは変更しない。旧DBの`article`表の行数581（Draft #85が候補として登録したもの。580件はエラー）。**WordPressの公開記事数ではない**。2026-11-12時点の公開記事数は`site-a.example`が70件、`site-b.example`が198件、**合計268件**（各サイトの`X-WP-Total`）。
- 0015マルチサイトスキーマ一本化、TX11後継D3修正、正式XLSX／WBS改訂と本番切替は後工程。D3未修正、サイト分離・無認証公開GET不成立、差分判定異常、Embedding次元不整合、**01:00実行の安全な記事数上限が未確定**の場合は本番活性化しない。
