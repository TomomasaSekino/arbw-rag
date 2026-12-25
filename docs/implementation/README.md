# ARBW 実装計画

ステータス：実装計画 v0.1 `main` 反映済み／工程5「製造」開始（2026-10-19 Human承認）

## 正本

- `ARBW_ImplementationPlan_v0.1.xlsx` — 工程Gate、製造WBS（28件）、判断Gate（19件）、実機成立性（11件）、実測計画（10件）、テスト引渡し（18件）、完了判定（16件）、参照台帳（11件）。
- PR #70のHumanレビューと `main` マージ、および2026-10-19の明示的な工程移行承認により、実装計画を製造の基準とする。設計引渡しに関する追加確認項目2〜5は工程開始の独立したHuman Gateとしない。

## 確定入力

- `docs/design/detailed/` のWorkflow v0.2、Data v0.1、Interface v0.1、Platform v0.1、Traceability v0.1（PR #63〜#67、mainマージ済み）
- `docs/03_development_process.md` の工程順と実装前環境成立性確認
- `docs/poc/Phase5_Final_Result.md` の実測結果と未達の保持

Data v0.1の承認表示とCHK-08 PASSはPR #69（merge `db85103`）で `main` に反映済みです。本計画では詳細設計の正本ファイルを重複変更しません。

## 工程移行の承認と継続確認

- 2026-10-19、Humanは「PR #70のマージを持って次工程に進むこと」を明示承認した（[PR #71への承認記録コメント](https://github.com/TomomasaSekino/ARBW/pull/71#issuecomment-6264213153)）。これにより工程5「製造」へ移行する。
- 詳細設計引渡し、残余決定事項、76要件の追跡、物理仕様の確認は、製造中に追跡する品質・引渡し項目であり、別の工程移行承認を要しない。
- Provider/model/dimension、chunking、timeout/retry、性能未達や運用・本番判断は、この承認で採択済みにならない。未決事項は担当Gateを維持する。
- `IMP-G1`の環境成立性と、別の本番配置Gate `IMP-GP`は混同しない。

## 開発環境と本番配置の分離

- `IMP-G1`：開発・fixture環境の実機成立性。OPEN-07／FB-01の99.9%本番判断を先行条件にしない。環境・権限・Secret等の実在確認は必要。
- `IMP-GP`：別工程の本番配置・公開Gate。OPEN-07／FB-01の要件所有者判断、必要な実測・運用承認がない限り閉じたままとする。
- `02_WBS`：28件のIDはすべて`WBS-`名前空間で設計・実測IDと区別。n8nの`WF-SYNC-01`／`WF-SEARCH-01`本体とWorkflow JSONのexport・GitHub版管理を明示した。

## 本計画の境界

1. 既存BlogWriterの稼働を継続し、ARBW初期RAG機能のみを対象とする。
2. Embedding provider/model/dimension、chunk size/overlap、未採択timeout/retry等を仮値で本番確定しない。
3. FB-01、FFB-03/04/05、DFB-02の上位判断は明示的なGateとして保持する。
4. 未承認項目に依存しないfixture作成・コード実装・E2E検証は進行可能だが、本番採用はGate通過後とする。
5. 環境成立性7観点の実機証跡なしで「実装完了」「検証可能」と判定しない。
6. 実装・単体テスト・結合テスト・運用設計・総合テストは後工程であり、本Excelの計画承認と混同しない。

## 製造への引渡し

- WBSの先行関係（`01_工程Gate`、`02_WBS`）
- Human判断と本番停止Gate（`03_判断Gate`）
- 実機 preflight／機微データ保護（`04_実機成立性`）
- DOPEN-01／IOPEN-03／NOPEN-02／NFR-PERF-03／OPEN-11等の追加実測（`05_実測計画`）
- 正常・異常・競合・rollback・性能・セキュリティの試験入力（`06_テスト引渡し`）

PR #70のマージとHumanの工程移行承認により、このWBSを製造工程の基準として使用する。
