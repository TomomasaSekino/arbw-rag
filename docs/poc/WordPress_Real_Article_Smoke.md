# WordPress Real Article Smoke

## 目的

公開済みの実記事1件だけを使い、`WordPress REST API → ingest → ローカルEmbedding → PostgreSQL/pgvector` の実経路が成立することを確認する。品質・性能評価、Query／Gold 20件の作成、検索Queryの実行は本workflowの範囲外とし、取得結果の確認後に別工程として扱う。

## 実行モード

workflow入力 `smoke_mode` で2つのモードを選ぶ。既定は `minimal`。

| モード | 経路 | DB書込み | 用途 |
| --- | --- | --- | --- |
| `minimal`（既定） | WordPress取得 → 正規化 → chunk生成 → **先頭chunk 1件だけ**Embedding → 生成条件検証 | **行わない** | 取込み側境界の成立確認（診断用） |
| `search` | Query → query Embedding → pgvector検索 → Top結果 → source metadata確認 | **行わない** | Phase 1検索経路の成立確認 |
| `full` | 上記minimalに加え全chunkのEmbeddingとpgvectorへの本投入 | 行う | 通常のingest経路 |
| `migrate` | preflight → 記事再index → search → Phase 2再測定 → baseline復旧 → 最終search を**順序保証された単一バッチ**で実行 | 行う | Embedding基盤移行 |

`minimal` は診断専用であり、`arbw_poc.minimal_smoke` として本番ingest経路（`arbw_poc.ingest`）から分離している。本番ingestを1chunkへ改変してはいない。

### minimal smokeの処理経路

```text
1. WordPress REST APIから公開済み記事を1件取得（GETのみ）
2. 論理ブロックへ正規化
3. chunk生成
4. 生成されたchunk数を安全なmetadataとして記録
5. 先頭chunk 1件だけをローカルEmbeddingへPOST
6. 返却vector 1件について固定生成条件（model ID／revision／dimensions）を検証
```

DBへは接続しない。記事本文・chunk内容・vectorはログにも証跡にも出さない。

### search smokeの処理経路

```text
1. 取込み済み記事1件を特定（article_id指定、未指定なら最新取込み分をSELECT 1行）
2. その記事のタイトルからQuery文字列を生成（Query/Goldは記事内容由来の1件）
3. ARBW /search へPOST（limitは既存の ARBW_SEARCH_LIMIT を使用）
4. query Embedding → pgvector検索 → Top結果取得
5. Top結果が対象article_idであること（Gold）とsource metadataの充足を検証
6. 内部distanceが応答に含まれないことを検証
```

WordPressへは再アクセスしない。DBはSELECT 1行のみで、書込みは行わない。Query文字列はRepositoryへ保存せず、証跡にはSHA-256だけを記録する。

## 範囲と非範囲

| 区分 | 内容 |
| --- | --- |
| 範囲 | 公開済み実記事1件のread-only取得、chunk化、Embedding生成、非機密metadata証跡の生成（`full`ではpgvectorへの書込みも含む） |
| 非範囲 | 検索Queryの生成・実行、Query／Gold候補の作成、品質評価、性能測定、複数記事の取込み |

WordPress本番データは変更しない。ingestはREST APIへGETだけを発行し、書込み先はVM内のPostgreSQLと証跡ファイルに限定する。SSHおよびWP-CLIは使用しない。

## 前提条件

- `docs/poc/Human_Verification_Commands.md`の前提条件をすべて満たす（self-hosted runner、Lima v2.2.0、Lunaホストのpython3）
- 開始時のVM状態が`aixiac=Stopped`、ASFNPS用`poc=Running`、`arbw-poc=Stopped`である
- `arbw-poc`内に`/opt/arbw-poc/runtime.env`、`/opt/arbw-poc/run/`、`/var/lib/arbw-poc/model-cache`が存在する
- `runtime.env`にWordPress接続情報が注入済みである（次節）

## HUMANが事前に設定する値

`initialize_runtime.sh`はWordPress接続情報を書き込まない。実記事smokeの前に、HUMANが`arbw-poc`内の`/opt/arbw-poc/runtime.env`へ次を追記する。値はVM内だけに保持し、GitHubへ送信せず、Gitへ追加しない。

| 変数名 | 要否 | 備考 |
| --- | --- | --- |
| `ARBW_WORDPRESS_BASE_URL` | 必須 | `https://`で始まるsite URL。REST APIのpathは含めない |
| `ARBW_WORDPRESS_USERNAME` | 任意 | Application Password使用時のみ |
| `ARBW_WORDPRESS_APP_PASSWORD` | 任意 | Application Password使用時のみ |
| `ARBW_WORDPRESS_TIMEOUT_SECONDS` | 任意 | 既定60秒（上限180）。未設定なら既定値を使う |
| `ARBW_EMBEDDING_URL` | 必須 | kuro-pcのOllama endpoint（`http://<private LAN IP>:11434`）。public Internetは拒否する |
| `ARBW_EMBEDDING_MODEL_DIGEST` | 必須 | `qwen3-embedding:0.6b` のOllama manifest digest（64桁） |

Embeddingはretryしない。loopback接続であり、`/embed`は同期handlerのため、`ReadTimeout`は「2 vCPU上でモデルがまだ計算中」を意味する。再POSTすると同じ重い推論が二重に走り、timeoutをかえって誘発する。

WordPress REST APIへのGETは`ARBW_WORDPRESS_TIMEOUT_SECONDS`（既定60秒）でtimeoutし、`ReadTimeout`／`ConnectTimeout`だけを最大3回まで線形backoff（2秒×試行回数）でretryする。HTTP 4xx／5xxはWordPress側の応答であり、retryせず即座に失敗させる。retry上限に達した場合は元のtimeout例外が上位へ返り、証跡には`error_type`だけを記録する。

任意の2値は「両方設定」または「両方未設定」だけを許可する。片方だけの設定はpreflightで停止する。未設定の場合、WordPressClientは認証なしで公開postを取得する。

workflow入力へURLや認証情報を書かせない。preflightは`configured`／`not configured`だけを表示し、値をActions logへ出さない。

## 自動実行

Embedding生成条件の移行中は、`main`へのmergeが起動するのは`ARBW Embedding Migration`だけである。既存のsearch smokeとPhase 2測定の自動起動は一時停止しており、いずれも手動dispatchで実行する。

移行前の索引には旧生成条件のベクトルが残っているため、再indexより先にsearchを実行してはならない。この順序は単一バッチ内で保証し、複数workflowの起動順序には依存しない。

### 索引に対する保証

workflow全体の実行順序は次のとおりであり、DB schema適用はbatchより前に置かれる。

```text
configure_from_runtime.sh → configure_database.sh → schema.sql
  → preflight → reindex → search → phase2 → restore → final_search
```

- `schema.sql`は`model_revision`の64桁化だけを行い、行を削除しない。したがってkuro-pc停止、接続失敗、model不在、digest不一致などでpreflightが失敗しても、既存の索引はそのまま残る。索引へ最初に触れるのはpreflight成功後の`reindex`である。
- 旧生成条件で書かれた行は削除せず残るが、検索は`model_id`と`model_revision`の両方で絞り込むため新生成条件の検索結果へ混入しない。`chunks`の主キーは`model_revision`を含み、`reindex`は対象記事の全revisionを置き換える。
- `phase2`は候補構成を順に書き込み、最後に測定した構成を索引へ残す。これはsearchで検証した構成と一致しないため、`restore`でruntime baseline構成を書き戻し、`final_search`でその状態に対して記事358が検索できることを確認してからmigrationを成功とする。
- `reindex`成功後にいずれかのstepが失敗した場合も、best-effortで`restore`を実行する。`restore`自体が失敗した場合は、元の失敗をそのまま`failure_stage`／`error_type`として報告したうえで、証跡の`restore_status`を`restore_failed`とする。証跡には記事本文、Query全文、ベクトル、DSN、endpoint、digest実値を含めない。
## HUMANが実行する操作

手動dispatchは再実行、および`minimal`／`full`モードの実行に使う。

1. GitHubのActions画面で`WordPress Real Article Smoke`を開く。
2. `Run workflow`を選び、対象の完全な40桁commit SHAを`target_commit`へ入力する。
3. workflow完了後、`TARGET_COMMIT`、8フェーズの結果、cleanup、最終VM状態、証跡summaryを確認する。

concurrency groupは`Luna Machine Verification`と共有する。ARBW Luna実機jobは常に直列化され、同じrunnerと`arbw-poc`を同時に使用しない。

## 自動実行する内容

1. LunaホストPython、checkout headと`target_commit`の完全一致、開始時VM状態、ASFNPS用`poc` baselineの確認
2. 対象commitだけを含む配布物とmanifestの生成
3. `arbw-poc`起動、既存runログのLunaローカル退避、`runtime.env`のSHA-256退避、source配置、runtime preflight、WordPress preflight
4. dedicated venv再作成、lock導入・完全比較、`pip check`、DB構成、単体テスト、source機密検査
5. Lima実値、ASFNPS用`poc`無変更、`arbw-poc`の2 vCPU／4 GiB／40 GiB、Lunaホスト情報の確認
6. ARBW／Embeddingサービス起動と`python -m arbw_poc.ingest --limit 1`の実行
7. 証跡のallowlist検証、Lunaローカルへの回収、`runtime.env`無変更の確認、checkout無変更と`git diff --check`
8. ARBW専用サービス停止、`arbw-poc`停止、最終VM状態の確認、証跡と作業ログの機密検査

途中失敗や割込みでもtrapでcleanupする。cleanupが操作するのはARBW専用サービスと`arbw-poc`だけであり、`aixiac`およびASFNPS用`poc`を起動・停止・変更しない。最終状態は`aixiac=Stopped`、`arbw-poc=Stopped`、ASFNPS用`poc=Running`とする。

## 証跡

証跡はGitへ自動commitしない。Lunaローカルへrun ID別に保存する。

```text
$HOME/arbw-poc-evidence/wordpress-real-article/<run id>/ingest.json
/tmp/arbw-wordpress-real-article-smoke-<UTC日時>-<PID>/run.log
```

`verify_wordpress_evidence.py`は、次の非機密metadataだけを許可するallowlistで検証する。allowlist外のfieldが1つでも存在すれば失敗する。

| 区分 | 項目 |
| --- | --- |
| 実行（共通） | run ID、対象Git commit、config ID、取得日時、実行コマンド、終了コード、VM状態、status |
| 失敗時（共通） | 上記に加え`error_type`（例外型名のみ）と`failure_stage`（`configuration`／`wordpress_fetch`／`embedding`／`repository`／`unknown`の固定値） |
| `minimal` | 記事ID、chunk数、Embedding実施chunk数（常に1）、dimensions、model ID、revision、Embedding latency、総latency |
| `full` | 記事件数、および記事ごとに記事ID、URL、タイトル、カテゴリID、タグID、更新日時、取得日時、本文SHA-256、chunk数、Embedding latency、総latency、model ID、revision、dimensions |
| `search` | 対象記事ID、query source、query SHA-256、結果件数、要求／適用limit、Top記事ID、Top chunk index、source metadata充足、distance非露出、request ID有無、embed／vector／総latency |

`verify_wordpress_evidence.py` は `--kind minimal` / `--kind search` / `--kind ingest` でモードに応じたallowlistを適用し、他の形状を相互に拒否する。失敗時の`failure_stage`には`search`を加える。

記事本文、生HTML、正規化本文、論理ブロック、Embeddingベクトル、全文Query、認証情報、DSN、DB passwordは標準出力・標準エラー・証跡・Actions logへ出さない。Actions run logへ出すのは検証済みの上記summaryと安全なコマンド識別子だけとする。

## 結果確認

成功時はActions logに次を表示する。

```text
WORDPRESS REAL ARTICLE SMOKE: PASS
TARGET_COMMIT=<sha>
RUN_ID=<run id>
evidence=<Luna local path>
log=<Luna local path>
```

失敗時は同じコマンドを反復せず、Actions run URL、対象commitと次の出力を確認する。

```text
WORDPRESS REAL ARTICLE SMOKE: FAIL
PHASE=<phase>
COMMAND=<safe command identifier>
LOG=<Luna local path>
EXIT_CODE=<code>
```

`CLEANUP=FAIL`が表示された場合は最終VM状態も確認する。合成データによる`Luna Machine Verification`の契約は変更していないため、既存のsynthetic smokeは従来どおり実行できる。
