# ARBW PoC 実行手順

本ディレクトリは、承認済みPoC計画のうち Query → Embedding → Vector Search、DOPEN-01／02、NFR-QLT-01、NFR-PERF-01、IF-03／IF-05の計測に必要な最小実装を保持する。正式な品質・性能実測は、Query／Gold候補に対するChatGPT独立レビューとHuman承認後に行う。

## 分離条件

- 実行先はLunaの専用Lima VM `arbw-poc` に限定する。
- ASFNPS用 `poc`、`aixiac`、それぞれのファイル・ポート・設定を変更しない。
- PostgreSQLはVM内だけで待受ける。ARBWはLimaがLunaホストのloopbackへ転送するが、Luna外へ公開しない。
- Embeddingはkuro-pc上の既存Ollamaを private LAN 経由で呼び出す。endpointはprivate LANのIPアドレスに限り、public Internetは拒否する。
- WordPressはREST APIで読み取る。SSHおよびWP-CLIは使用しない。
- 生HTML、正規化本文、論理ブロックはVM内のPostgreSQLで別カラムに保持し、Git Repository、ログ、証跡へ保存しない。
- Secretは環境変数で注入し、`.env`をcommitしない。

## 固定したEmbedding生成条件

- Provider: kuro-pc上の既存Ollama（private LAN、`/api/embed`）
- Model: `qwen3-embedding:0.6b`
- Identity: Ollama manifest digest（64桁）。`ARBW_EMBEDDING_MODEL_DIGEST` でhostごとに注入し、`/api/tags` の実値と照合する
- Dimensions: `1024`、`truncate: false`
- Normalization: Ollamaが返すL2正規化済みベクトルをそのまま使用する
- Query prompt: 検索条件テキストにのみ従来と同一のprompt（`Instruct: ...
Query:`）を付与し、文書チャンクには付与しない

Embeddingサービスはarbw-poc VM内では動かさない。VM内で起動するのはARBW（`127.0.0.1:18080`）だけである。kuro-pc停止中はEmbedding／SearchをunavailableとしてPoC制約上許容し、LunaからOllamaを起動・停止しない。

## プロセス

```text
WordPress REST API -> ingest CLI -> local Embedding HTTP -> PostgreSQL/pgvector
search request -> ARBW HTTP -> local Embedding HTTP -> PostgreSQL/pgvector -> metadata result
```

## 起動概要

1. `poc/lima/arbw-poc.yaml` からVMを作成する。自動起動は設定しない。
2. `poc/scripts/bootstrap_vm.sh` をVM内で実行する。
3. 新headのmanifestと一致するsourceだけを `/opt/arbw-poc` に配置し、`poc/scripts/install_python.sh` を実行する。既存venvは固定パス確認後に再作成し、runtime・test・build依存を固定した`poc/requirements.lock`を`--no-deps`で導入する。editable installは`--no-build-isolation --no-deps`とし、`pip check`と`pip freeze --all`のlock完全比較を必須とする。比較時にlock外で許可するdistributionは当該editable projectの`arbw-poc`だけであり、pip自体もlockする。
4. `poc/scripts/initialize_runtime.sh` でVM内限定のSecretを環境変数ファイルへ注入し、DBを初期化する。WordPress接続情報はこのファイルへHumanが別途注入する。
5. `poc/scripts/start_services.sh` でARBW（`127.0.0.1:18080`）を起動する。Embeddingはkuro-pc上のOllamaを使うため、VM内では起動しない。
6. Luna上の`collect_luna_host.py`がLima v2.2.0の`limactl list --format=json`からVM状態と実リソースを取得・検証し、そのhost snapshotを使って`poc/scripts/run_smoke.sh TARGET_GIT_COMMIT`で合成データによる検索経路を確認する。
7. WordPress接続情報の注入後、対象commit、config ID、VM状態、証跡パスを指定して `python -m arbw_poc.ingest` を実行し、REST APIを含む実経路スモークを行う。
8. 検証終了時は `poc/scripts/stop_services.sh` でARBW専用プロセスだけを停止する。

検索APIは要求受付時にrequest IDを生成し、Embedding呼出、Vector Search、応答まで同じIDを構造化ログと応答へ付与する。検索結果は記事ID、URL、タイトル、記事更新日時、チャンク順序だけを返し、内部distance／関連度スコアを返さない。呼出元の要求件数に対し、`ARBW_SEARCH_LIMIT` をARBW側上限として適用する。

正式実測ではcanonical JSONのSHA-256へChatGPT独立レビューとHuman承認を結び付けた受入用20件を用意し、ARBWを上限5／10／20の各configで別々に起動して評価CLIを実行する。調整用6件は`dataset_kind=tuning`、受入用20件は`dataset_kind=acceptance`として混同を拒否する。Query／Gold本文を変更するとSHA-256が変わり、旧承認は再利用できない。呼出元は全configで20件を要求する。各configで20件のwarm-upを合否対象外として実行した後、同じ20件を5周した100要求だけを測定するため、5件configだけ測定回数が増えることはない。p50／p95／p99は成功要求に対するnearest-rank法 `ceil(p × N)`（1始まり、補間なし）で算出し、失敗は別集計する。

全証跡にはrun ID、対象Git commit、config ID、取得日時、実行コマンド、終了コード、VM状態を付与する。記事台帳には記事ID、URL、タイトル、カテゴリID、タグID、更新日時、取得日時、本文SHA-256だけを保存する。記事本文、検索Query、Embeddingベクトル、認証情報は標準出力や証跡へ出さない。

WordPress REST APIの実経路確認はGitHub Actionsの`WordPress Real Article Smoke`をmanual dispatchし、公開済み実記事1件だけをread-onlyで取得する。接続先と認証情報はworkflow入力ではなく`arbw-poc`内の既存`runtime.env`から読み、preflightは`configured`／`not configured`だけを表示する。証跡はGitへ自動commitせず、Lunaローカルへrun ID別に保存する。既定の`minimal`モードは WordPress取得 → 正規化 → chunk生成 → 先頭chunk 1件だけEmbedding → 生成条件検証 までを診断用に確認し、DBへは書き込まない（`arbw_poc.minimal_smoke`）。`search`モードは取込み済み実データに対して Query → query Embedding → pgvector検索 → Top結果 → source metadata を確認する（`arbw_poc.search_smoke`）。QueryはRepositoryへ保存せず証跡にはSHA-256だけを記録し、DB書込みもWordPress再取得も行わない。`full`モードは従来どおり本番ingest経路（`arbw_poc.ingest`）を実行する。検索Queryの生成・実行、Query／Gold作成、品質・性能評価は本smokeの範囲外とする。手順は`docs/poc/WordPress_Real_Article_Smoke.md`に従う。

Luna実機検証はGitHub Actionsの`Luna Machine Verification`をmanual dispatchし、LunaホストOS上のself-hosted runnerから実行する。薄いwrapperが`poc/scripts/human_verify.sh`の安全・cleanup・証跡契約をmachine modeで再利用する。標準出力と標準エラーはActions run logおよびLunaローカルの一意なログへ記録し、既存`/opt/arbw-poc/run/`の退避物はLunaローカルだけに保持する。`runtime.env`、作業ログ、既存runログはGitHubへ送信せず、Gitへ追加しない。

機密情報検査はRepository全通常ファイルの鍵・認証情報・Secret実値・記事本文・Embeddingベクトルを検査する。全文Queryは原則禁止し、`docs/poc/Query_Gold_Candidates.md`、`docs/poc/query-gold/tuning.json`、`docs/poc/query-gold/acceptance.json`だけに許可する。このallowlistでも記事本文とEmbeddingベクトルは禁止する。
