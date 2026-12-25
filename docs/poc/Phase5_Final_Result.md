# Phase 5 最終結果

## Status

Approved（2026-09-15／PR #59）。Formal Phase 5、Safe Report、最終結果、Data／NonFunctional／Traceabilityへの反映がmain上で整合したため、ARBW PoCを正式完了とする。DOPEN-01の採用値なし、NFR-PERF-03未達、NOPEN-02残余は後続設計へ引き継ぐ。

## 1. 正式証跡

| 項目 | 値 |
|---|---|
| Formal Phase 5 workflow | [Phase 5 Final run 34783842191](https://github.com/TomomasaSekino/ARBW/actions/runs/34783842191) — SUCCESS |
| Run ID | `p5-34783842191-1` |
| Target commit | `7fc75975b22908c1cb249a72281b1d2056c117f0` |
| Safe aggregate | [Phase 5 Safe Report run 34791165630](https://github.com/TomomasaSekino/ARBW/actions/runs/34791165630) — SUCCESS |
| Formal-run manifest | [Phase5_Formal_Run.json](Phase5_Formal_Run.json)。run ID・target commit・source runの一致を確認 |
| Dataset | `acceptance-v1`、SHA-256 `53fcf4215b234a12079655661d8d781ff232631fb18dd70a8f3a568627e84ae1` |
| Corpus | WordPress公開済み通常投稿 69 記事（本runで固定） |
| 検索候補 / result limit | `chunk700-overlap0` / 5 |
| Strict verifier | `PHASE5_FINAL_EVIDENCE=verified` |
| Formal evaluable / shared Ollama gate | `true` / PASS（14観測の独立再計算を含む） |
| DB restore / runtime.env | `restored` / ハッシュ不変 |
| 最終Lima状態 | `aixiac=Stopped`、ASFNPS用 `poc=Running`、`arbw-poc=Stopped` |

正式runのrequest/article/fault単位のraw evidenceは承認済み契約に従ってLunaローカルに保持し、Actions artifactへアップロードしない。本書の数値は正式runと一致するSafe Reportのsafe aggregateから転記した。Phase 4の値はPhase 5最終値に流用しない。

## 2. 正常系の実測

| 項目 | Phase 5の結果 | 判定 |
|---|---:|---|
| Index IF-03要求 | 1,188件成功 / 0件失敗 | 正常処理完了 |
| IF-03成功要求 p50 / p95 / p99 / 最大 | 1,269.263 / 1,527.803 / 1,779.274 / 7,136.284 ms | timeout候補算出に使用 |
| 記事単位の最大処理時間 | **39,337.008 ms** | **NFR-PERF-03（30,000 ms）未達** |
| Top-5 | 18/20 | NFR-QLT-01 PASS |
| 検索の正常要求 | 100件成功 / 0件失敗 | NFR-PERF-01 PASS |
| 検索client-observed E2E p95 | 332.52725000011196 ms（表示上332.527 ms） | NFR-PERF-01 PASS |
| IF-05 Embed p99 | 281.415 ms | timeout候補算出に使用 |
| non-IF-05 E2E p95 | 152.682 ms | IF-05 timeout上限算出に使用 |

Percentileはevidenceの `nearest-rank` 法による。NFR-PERF-01は100件全件成功、および95件以上が2,000 ms以内という既存の判定条件でstrict verifierがPASSと判定した。p95表示値だけで合否を代用しない。

## 3. 最終分類

| 対象 | Phase 5最終値・分類 | 根拠と引渡し |
|---|---|---|
| DOPEN-01 | **不採用（`rejected`）、採用値 `null`** | `chunk700-overlap0` はPhase 3で選定した本runの候補だが、記事最大39,337.008 msがNFR-PERF-03の30秒を超過。品質・検索性能だけを根拠に採用しない |
| DOPEN-02 | **採用（`adopted`）、5件** | Top-5 18/20、検索100/100成功、NFR-PERF-01 PASS |
| NFR-QLT-01 | PASS | Top-5 18/20 |
| NFR-PERF-01 | PASS | 検索100/100成功、E2E p95 332.52725000011196 ms、strict verifier PASS |
| NFR-PERF-03 | **FAIL** | 記事最大39,337.008 ms > 30,000 ms |
| IF-03 timeout | 1,800 ms | 正常要求p99 1,779.274 msを100 ms単位で切上げ |
| IF-03 retry | **未採択（`null`）** | 正常時の記事最大処理時間が30秒予算を超え、retry候補の予算条件を満たさない |
| IF-05 timeout | 290 ms | Embed p99 281.415 msを10 ms単位で切上げ。算出された上限1,840 ms以内 |
| IF-05 retry | 0 | 固定条件を再確認 |
| NOPEN-02 | **部分結果のみ、`remaining_open=true`** | IF-03 retryとPoC対象外の残余項目を後続設計へ引き渡す |

DOPEN-01の容量根拠は[Phase 3最終選定](Phase3_Final_Selection.md)に記録されたPhase 2の1,000記事外挿（`chunk700-overlap0` で約0.52 GB）を使用する。容量見込みは成立しても、NFR-PERF-03未達を相殺しない。Phase 4でも記事最大50,385.356 msが観測されており、本runは未達を再確認した。両runの値を混同しない。

## 4. 障害試験と環境復元

Phase 4と同じIF-03 / IF-05 fault matrixを実施した。正式runはfault injection完了、request-level evidenceのstrict verifier、DB restore、runtime.env不変およびLima最終状態の全てがSUCCESSである。異常系の個別件数や結果はSafe Reportの集計対象外なので、本書では推測で補わない。

## 5. 設計への引渡しとPoC完了ゲート

- DOPEN-01は採用値なしの不採用として、NFR-PERF-03の未達値、実行条件、性能上の阻害をData／NonFunctional基本設計とTraceabilityの関連OPENへ返す。PoC内で閾値や候補を変更しない。
- DOPEN-02は5件の採用値と本書の正式証跡をInterface／Data基本設計とTraceabilityの関連OPENへ反映する。
- NOPEN-02には本書のIF-03 / IF-05部分結果のみを反映し、IF-03 retryおよびIF-01／IF-02／IF-04、同期系の待機・backoff、滞留判定しきい値をOPENのまま残す。
- [PoC計画](ARBW_PoC_Plan.md)に列挙された結果成果物・反映先と、本書およびLunaローカルevidenceの正本関係を整合させる。必要なTraceability／設計反映を別PRで確認し、そのmainマージ後にPoC全体の正式完了を判定する。

PR #59のmainマージをもって本書の最終判断と設計反映をHuman承認済みとし、ARBW PoCを正式完了とする。DOPEN-01、NFR-PERF-03、NOPEN-02の残余は解決済みに読み替えず、記録どおり後続設計へ引き継ぐ。
