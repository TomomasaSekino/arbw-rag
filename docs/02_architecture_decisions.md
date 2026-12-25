# アーキテクチャ決定事項

ステータス：現行決定事項

## AD-001 既存記事生成ワークフロー

初期ARBW実装中は、既存のSEO記事生成n8nワークフロー（BlogWriter）を大きく変更しない。

## AD-002 制御基盤（2026-11-12決定によりn8n実行方式を再採用）

ARBWの初期RAG機能は、既存BlogWriterへ直接組み込まず、専用のn8nワークフローから制御する。

ワークフローは単一ワークフローを基本とし、テストおよび保守コストを抑えるため、機能を実用上必要最小限のノード数へまとめる。

**2026-11-12のオーナー決定が優先：2026-11-10の「受付だけn8n／Python workerへ移管」は撤回。WordPress記事取得・チャンク分割・Embedding呼出と検証・PostgreSQL反映まで、すべてluna上の共有n8nのワークフローで実行する。単一の主ワークフローを基本とし、内部のサブワークフロー分割は実装設計で決める（外部worker・読取サービスを作らない）。PR #85の45ノード版は資産単位で再評価し、旧承認をそのまま本番承認としない。正式XLSX/WBS/工数見積の全面改訂は別工程。**

## AD-003 Excel依存

ARBWは、既存のExcelジョブキューまたは記事管理スプレッドシートへ依存しない。

既存記事には対応するExcelレコードが存在しない場合がある。

## AD-004 WordPressを記事の正本とする

記事本文の正本はWordPressとする。

ARBWは検索・再利用・管理に必要な派生データを保持するが、WordPressに代わる記事本文の正本とはしない。

## AD-005 WordPress記事取得経路（旧方針・AD-009で置換）

WordPressサーバーはローカルDocker環境とは別環境にあり、SSHでアクセス可能である。

WordPressサーバー上でWP-CLIの利用およびJSON形式の記事一覧取得が可能であることを確認済みである。

初期実装における記事取得経路は、SSH + WP-CLIを基本方針とする。

**2026-11-12追記：この経路は旧単一サイト設計の記録であり、現行移行設計では採用しない。AD-009の無認証・公開記事限定WordPress REST GETが優先する。**

## AD-006 知識データストア

記事同期状態、チャンク、Embedding、検索用メタデータ、関連する処理状態等のRAG用派生データについては、PostgreSQL + pgvectorを現時点の採用方針とする。

WordPress記事本文を重複して正本管理するためのデータベースとはしない。

## AD-007 初期開発優先順位

初期開発では、将来拡張を先回りして作り込むことより、RAG機能とBlogWriter連携を成立させ、安定運用できる状態にすることを優先する。

承認済み要件を満たすために必要でない将来機能は、初期実装へ追加しない。

## AD-008 ARBWのシステム構成

ARBWはBlogRAGを別コンポーネントとして内包する複数独立システム群とはせず、現時点ではARBWとBlogRAGを同一システムとして扱う。

初期機能はRAGを中心に構築し、既存BlogWriterと連携可能とする。

ライティング支援、キーワード、リライト、SNS、Search Console連携、学習・評価等の機能は、初期機能成立後にARBWのサブ機能として段階的に設計・追加する。

将来機能を初期段階で独立システムとして固定しない。

## AD-009 ARBWのmacOSネイティブDBと共有n8n処理（2026-11-12 オーナー改訂）

ARBWのWordPress REST GET、差分判定、チャンク生成、Embedding呼出・検証、DB関数呼出、結果記録は**すべてlunaの共有n8n**で行う。外部Python worker、独立読取サービス、ARBW専用秘密ファイルを作らない。共有n8nの`N8N_CONCURRENCY_PRODUCTION_LIMIT=1`を維持する。PostgreSQL 16＋pgvectorはlunaのmacOSネイティブ環境とし、Embeddingは**kuro-pcの既存Ollama（LAN経由）か外部Embedding API**をn8n HTTP Requestノードから使用する。lunaへのOllama追加導入は必須としない。モデル・DBベクトル次元は選定後に一致を検証する。

**通常同期は毎日01:00 JST（Asia/Tokyo）に1回の増分同期**。初回全件はオーナーが時刻を選ぶ手動の別実行とし、通常は更新・追加記事のみ本文取得・チャンク更新・Embedding生成する。**ASFNPSの07:30／12:30／19:30 JSTの前後は実行しない。** 1回の記事数上限は、01:00に始めて07:30の禁止帯の前に確実に終わる件数を、1記事の工程別実測から決める。実行中の時刻照合・途中打切りは設けない。

**WordPress側はBR-09の公開済み通常投稿（`post`かつ`publish`）に限定し、資格情報を一切使用しないHTTPS REST GETで取得する。** サイトごとの認証Credential・秘密ファイルは不要。秘密情報を含まない固定サイト一覧に`siteId`・base URL・`account_id`を定義し、**全サイト共通のHTTP Requestノード1つ**で取得する。URLはサイト一覧のbase URLに`/wp-json/wp/v2/posts`を足して組み立てる。HTTP Requestは`authentication: none`、`method: GET`。`account_id`／`wp_post_id`でサイトを分離する。PR #88ではBR-10・BR-11・FR-10・FR-11を引き継ぎ、認証が不要なためFR-12「アカウント別認証」は削除する。

**秘密情報の管理方針は維持**。Postgres接続と外部Embedding APIの鍵のみ共有n8n Credentialsへ集約し、`.env`・OS環境変数・ソース・GitHub・Workflow JSON・ログに残さない。lunaの`N8N_BLOCK_ENV_ACCESS_IN_NODE=true`を前提にCodeノードから`$env`・`require`を使わない。チャンク分割は依存ライブラリなしJavaScript、EmbeddingはHTTP Request、0005〜0009 SQL関数はPostgresノードから実行する。配備時は対象Workflow ID allowlist・確定SHA・バックアップ・差分外更新拒否を維持する。

Embeddingモデル変更時は既存チャンクから新モデル用ベクトルを別世代に再生成し、モデル識別・次元・検索品質を確認後に一括切替する。異なるモデルのベクトルを検索世代に混在させない。DBのD3既知不具合（残留ST-02を現所有者がfailed確定できない）は未修正で、本番活性化前に後継migrationと回帰PASSが必要。DBのLaunchDaemon登録には承認済みsudoが必要。CI用Limaは維持可能だが本番ランタイムはLima/Dockerを使わない。

詳細：`docs/design/deltas/ARBW_MACOS_NATIVE_PLATFORM_DESIGN_20261110.md`、準備手順：`docs/implementation/ARBW_MACOS_MIGRATION_RUNBOOK_20261110.md`。#93のPython worker設計は2026-11-12決定によって置換（有効な不変条件のみ再利用）。PR #88のマルチサイト要件との不一致、正式XLSXと実装は後続工程で解消する。本決定は本番デプロイ・旧環境停止・PRマージの許可ではない。
