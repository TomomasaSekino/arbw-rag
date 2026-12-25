# ARBW 詳細設計

ステータス：詳細設計5ブック `main` マージ済み（PR #63〜#67）。工程5「製造」への移行はPR #70マージと2026-10-19のHuman明示承認により確定。

本ディレクトリでは、承認済みの基本設計／外部設計とPoC正式結果を確定入力として、ARBW初期リリースの詳細設計成果物を管理する。

## 正本と確定入力

GitHub `main` を唯一の正本（SoT）とする。詳細設計は次の承認済み成果物を変更せずに入力として扱う。

2026-11-17 以降の現行設計 = 詳細設計 xlsx（Workflow v0.2・Data v0.1 ほか各ブックの承認版）＋ docs/design/ledger/ の現行設計台帳。xlsx への統合は v0.3 で行う。

- System基本設計 v1.3
- Function基本設計 v1.6
- Interface基本設計 v1.2
- Data基本設計 v1.2
- NonFunctional基本設計 v1.2
- Traceability v1.1
- `docs/poc/Phase5_Final_Result.md`

PoC正式結果のうち、DOPEN-01の採用値なし、NFR-PERF-03未達、IF-03 retry未採択、NOPEN-02残余は解決済みに読み替えない。

## 成果物構成

詳細設計は責務境界を維持するため、次の5ブックに分割する。正式成果物はExcelで作成する。

| No. | 予定ファイル | 設計領域 | 主な引渡し元 |
|---|---|---|---|
| 1 | [`ARBW_DetailedDesign_Workflow.xlsx`](./ARBW_DetailedDesign_Workflow.xlsx) | n8nワークフロー、ノード、処理順序、状態更新、排他、再実行 | FHND-06、NHND-02（v0.2 Approved／PR #67） |
| 2 | [`ARBW_DetailedDesign_Interface.xlsx`](./ARBW_DetailedDesign_Interface.xlsx) | WP-CLI、JSON物理スキーマ、認証情報注入、証明書、エラー処理、環境設定 | IHND-03（v0.1 Approved／PR #65） |
| 3 | [`ARBW_DetailedDesign_Data.xlsx`](./ARBW_DetailedDesign_Data.xlsx) | PostgreSQL／pgvector、テーブル、カラム、制約、索引、SQL、トランザクション、クリーンアップ | DHND-03（v0.1 Approved／PR #63） |
| 4 | [`ARBW_DetailedDesign_Platform.xlsx`](./ARBW_DetailedDesign_Platform.xlsx) | 測定点、Secret、GitHub Actions権限、復旧後整合化、製品設定・パラメータ | NHND-02（v0.1 Approved／PR #64） |
| 5 | [`ARBW_DetailedDesign_Traceability.xlsx`](./ARBW_DetailedDesign_Traceability.xlsx) | 要件・基本設計ID・詳細設計ID・未決定事項・検証観点の対応 | THND-01（v0.1 Approved／PR #66） |

## 着手順

1. Workflow：外部サービスの製品選定に依存しない実装単位と制御境界を確定する。
2. Data：論理データを物理化し、Workflowが使用する永続化・排他・トランザクション契約を確定する。
3. Interface：採用先と実環境条件が必要な箇所を除き、物理I/Fと設定項目を確定する。
4. Platform：先行3ブックの実装方式を受け、非機能の具体設定と測定点を確定する。
5. Traceability：各ブックの承認時に逐次更新し、詳細設計完了時に全76要件と引渡し事項の充足を確認する。

後続ブックが先行ブックの確定事項を変更する必要が生じた場合は、下位だけで変更せず、影響元へフィードバックして別の管理差分とする。

## 未決定事項の扱い

詳細設計が直接決定先となる残余は、少なくとも次の3項である。

| 項目 | 詳細設計で決める範囲 | 扱い |
|---|---|---|
| FOPEN-02残余 | WP-CLIフィールド名と内部項目の物理対応 | Interface／Dataで確定する |
| FOPEN-05実装方式 | 同一記事の重複実行をスキップする排他機構と取得・解放順序 | Workflow／Data／Platformで整合させる |
| DOPEN-03残余 | Embedding生成条件切替時のトランザクション境界と索引入替方式 | 初期リリースで切替を採用する場合に確定する。未採用のまま暗黙実装しない |

次の事項は詳細設計だけで勝手に確定しない。

- OPEN-01／IOPEN-01：Embedding生成サービス採用先と外部送信可否
- OPEN-03／04／12、IOPEN-02：実環境・WordPress運用の確認事項
- OPEN-05／06／08／09、IOPEN-05、NOPEN-03／04：運用設計事項
- OPEN-11、IOPEN-03、DOPEN-01、NOPEN-02：実装計画で必要な追加実測サイクルとHuman承認条件を定義し、製造・テスト設計・運用設計へ引き渡す事項
- OPEN-07：要件所有者の判断事項

未決定値を仮の正式値として埋めない。物理設計を継続できる箇所は設定項目または制約として分離し、値の決定主体と期限を保持する。

## 製造への引渡しと継続確認

5ブックのHumanレビューと `main` マージは完了している。FHND-06／IHND-03／DHND-03／NHND-02／THND-01の受領結果、残余事項の引渡し、76要件の追跡、物理仕様と検証観点の整合は製造中も確認する。ただし、これらを独立したHuman工程移行Gateとはしない。工程5への移行はPR #70のマージと2026-10-19のHuman明示承認による。

未決定の技術条件、本番採用、性能合格等は、この移行によって自動承認されない。

## 承認

本構成と着手順は、この文書を追加するPRのHumanレビューと `main` マージをもって詳細設計の開始基準として承認する。
