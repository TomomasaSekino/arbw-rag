# ARBW 文書一覧

## 現行・正本

- `00_project_definition.md` — 現行のARBW定義および開発方針
- `01_requirements_current.md` — 確定済みの要件定義
- `02_architecture_decisions.md` — 現時点までに承認済みのアーキテクチャ決定事項
- `03_development_process.md` — 開発工程、成果物形式、GitHub SoT運用方針
- `slides/ARBW_要件定義書.pptx` — 要件定義の正式レビュー用成果物
- `design/basic/README.md` — 基本設計／外部設計の6冊構成と設計境界

## 工程状態：製造（工程5）に移行済み

詳細設計5ブック（PR #63〜#67）および実装計画 v0.1（PR #70、merge `c84393b`）は `main` に反映済みです。2026-10-19のHumanによる工程移行承認に基づき、工程5「製造」を開始します。Data承認記録はPR #69（merge `db85103`）で反映済みです（Data v0.1 Approved、CHK-08 PASS）。詳細設計の追加確認項目2〜5を工程移行の停止Gateにはせず、引渡し・追跡性の確認は製造中も継続します。未決定値・上位フィードバックを採択済みとして扱いません。

## 基本設計／外部設計（承認済み）

成果物は `design/basic/` 配下で以下の6冊に分割して管理します。

1. `ARBW_BasicDesign_System.xlsx`
2. `ARBW_BasicDesign_Function.xlsx`
3. `ARBW_BasicDesign_Interface.xlsx`
4. `ARBW_BasicDesign_Data.xlsx`
5. `ARBW_BasicDesign_NonFunctional.xlsx`
6. `ARBW_BasicDesign_Traceability.xlsx`

## 参考・履歴資料

- `reference/legacy_wordpress_rag_design.md` — 以前のWordPress RAG設計案。経緯追跡用に保持し、現行文書と競合する場合は正本としない
- `reference/project_overview_legacy.txt` — 過去のARBW概要。履歴資料として保持

## 正本優先順位

文書間で内容が競合する場合、`docs/reference/` 配下の履歴資料より、`docs/` 直下および `docs/design/` 配下の現行文書を優先します。
