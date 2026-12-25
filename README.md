# ARBW — WordPress記事を活用するRAG基盤

An implemented RAG foundation that incrementally syncs published articles from two WordPress sites.
It chunks content, generates Voyage embeddings, and stores versioned knowledge in PostgreSQL with pgvector.
An authenticated search API returns the five most relevant results using exact vector similarity.

## 概要

ARBWは、2つのWordPressサイトの公開記事を差分同期し、本文をチャンクに分割してEmbeddingを生成し、PostgreSQL 16とpgvectorに格納する**RAG（Retrieval-Augmented Generation）の検索基盤**です。更新時は検証済みの世代へ切り替え、認証付きの知識検索APIから関連度上位5件を取得できます。

## アーキテクチャ

```mermaid
flowchart TD
    WP["WordPress REST API<br/>2サイトの公開記事"] --> SYNC
    subgraph SYNC["n8n — WF-SYNC-01"]
        A["公開記事一覧の完全性検証"] --> B["差分判定"]
        B --> C["本文取得・チャンク分割"]
        C --> D["Voyage Embedding"]
        D --> E["検証済み世代への切り替え"]
    end
    SYNC --> DB[("PostgreSQL 16 + pgvector<br/>記事・チャンク・1024次元ベクトル")]
    DB --> SEARCH
    subgraph SEARCH["n8n — WF-SEARCH-01"]
        F["認証付きWebhook"] --> G["検索クエリのEmbedding"]
        G --> H["厳密なベクトル類似度検索"]
        H --> I["関連度上位5件を返却"]
    end
    GH["GitHub Actions<br/>マージ時の配備・承認済みの実行"] -.-> SYNC
    GH -.-> SEARCH
```

同期は公開記事一覧の整合性を検査した後、追加・更新・削除／非公開化を判定します。検索は公開中の検証済み世代だけを対象とし、近似探索ではなく厳密なコサイン距離の検索を行います。

## 採用技術

| 領域 | 技術 |
| --- | --- |
| ワークフロー | n8n（同期・検索API） |
| データベース | PostgreSQL 16、pgvector |
| Embedding | Voyage `voyage-4-large`、1024次元 |
| CI/CD・運用 | GitHub Actions |
| 配備・診断・検証 | Python、pytest |

## 実装実績（2026-11-17）

| 項目 | 実測・稼働設定 |
| --- | --- |
| 公開記事の初回取り込み | **269件／2サイト、失敗0件** |
| 取り込み処理時間 | **約4秒／記事** |
| 知識検索API | **994msで5件応答** |
| 定期差分同期 | **毎日01:00 JST**（Asia/Tokyo） |
| pytest（`manufacturing/tests`） | **552件収集**（311件成功、241件スキップ） |
| pytest（`poc/tests`） | **507件収集**（507件成功） |
| pytest合計 | **1,059件収集**（818件成功、241件スキップ） |

テスト件数の数え方：成功CI （開発用の非公開リポジトリの Actions run 44017557663） の `repository-verification` で実行した `python -m pytest -p no:cacheprovider -q manufacturing/tests` と `python -m pytest -p no:cacheprovider -q poc/tests` の進捗表示を集計（別ステップで再実行する単独テストは加算しない）。

注：`manufacturing/tests` の241件のスキップは `conftest.py` の「isolated PostgreSQL pgvector fixture not configured」によるもので、DBのない `repository-verification` ジョブの結果です。DB統合テストは別の `manufacturing-postgres-contract` ジョブで実際のPostgreSQL＋pgvectorに対して実行しています。

実測の根拠：取り込みは[現行設計台帳（Workflow・Data）](docs/design/ledger/ARBW_CURRENT_DESIGN_LEDGER_WORKFLOW_DATA.md)の実機証跡、検索は（開発用の非公開リポジトリの Actions run 44008202267）、定期同期は[Schedule設計差分](docs/design/deltas/ARBW_SYNC_TIME_WINDOW_20261116.md)を参照してください。

## 設計上の特徴

- **公開記事一覧の完全性とfail-closed**：取得した全ページの整合性と`X-WP-Total`の件数一致を確認。不完全な場合、そのサイトの取り込み・除外を行いません。
- **記事単位ロックと世代管理**：所有者を検証して記事ごとに排他制御し、準備・検証済みの新世代へ原子的に切り替えます。失敗しても旧公開世代で検索を継続します。
- **部分失敗と安全な診断**：記事・サイト別に失敗を分類し、安全なイベントログと実行診断を保存。本文・認証情報・Embeddingベクトルは診断結果に含めません。
- **DBの最小権限**：同期用と検索用のロールを分離。検索ロールは必要な参照権限だけを持ち、更新権限を与えません。
- **秘密情報の分離**：接続・認証情報はn8n Credentialsで扱い、Workflow定義やソースコードへ埋め込みません。
- **時間窓ガード**：同居する処理の時間帯と競合しないよう、次の禁止帯を基準に記事着手可否を判定し、残時間が不足すれば後続日に繰り越します。
- **承認と配備の分離**：GitHub Actionsでオーナーによるマージ後に配備し、オーナーの承認済みコメントや手動実行経路で実行・診断できます。

## 開発プロセス・設計資料

要件定義 → **基本設計6冊** → **詳細設計5冊（xlsx）** → トレーサビリティ → 製造という順序で成果物を整備しています。設計変更は差分として記録し、PRごとに設計側レビューとCI検証を行います（文書だけの変更はCI対象外）。

- **要件定義**：[現行要件](docs/01_requirements_current.md)
- **基本設計6冊**：[System](docs/design/basic/ARBW_BasicDesign_System.xlsx)、[Function](docs/design/basic/ARBW_BasicDesign_Function.xlsx)、[Interface](docs/design/basic/ARBW_BasicDesign_Interface.xlsx)、[Data](docs/design/basic/ARBW_BasicDesign_Data.xlsx)、[NonFunctional](docs/design/basic/ARBW_BasicDesign_NonFunctional.xlsx)、[Traceability](docs/design/basic/ARBW_BasicDesign_Traceability.xlsx)
- **詳細設計5冊**：[Workflow](docs/design/detailed/ARBW_DetailedDesign_Workflow.xlsx)、[Interface](docs/design/detailed/ARBW_DetailedDesign_Interface.xlsx)、[Data](docs/design/detailed/ARBW_DetailedDesign_Data.xlsx)、[Platform](docs/design/detailed/ARBW_DetailedDesign_Platform.xlsx)、[Traceability](docs/design/detailed/ARBW_DetailedDesign_Traceability.xlsx)
- **設計差分**：[docs/design/deltas/](docs/design/deltas/)（[同期・時間窓](docs/design/deltas/ARBW_SYNC_TIME_WINDOW_20261116.md)、[検索](docs/design/deltas/ARBW_SEARCH_WORKFLOW_DECISIONS_20261116.md)）
- **現行設計台帳**：[Workflow・Data](docs/design/ledger/ARBW_CURRENT_DESIGN_LEDGER_WORKFLOW_DATA.md)、[Interface・Platform](docs/design/ledger/ARBW_CURRENT_DESIGN_LEDGER_INTERFACE_PLATFORM.md)
- **製造・検証**：[manufacturing/README.md](manufacturing/README.md)、[実装計画](docs/implementation/README.md)

## リポジトリ構成

- [`manufacturing/`](manufacturing/)：n8n Workflow、SQL、versioned migrations、配備用Python、製造テスト。
- [`docs/`](docs/)：要件、基本・詳細設計、差分台帳、実装計画と運用文書。
- [`poc/`](poc/)：技術検証コード、実験・測定の証跡とpytestテスト。

## 実行環境について

実行には専用のn8n環境、PostgreSQL 16＋pgvector、各種Credentialと外部Embedding APIへの接続設定が必要です。**このリポジトリを取得するだけでは動作しません。**

`.github/workflows` の定義は参考として公開している。公開リポジトリでは Actions を無効にしている。
