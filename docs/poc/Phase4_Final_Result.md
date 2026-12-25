# Phase 4 最終結果

## Status

Proposed. 本記録を導入するPRの `main` マージをもってHuman承認とする。

## 1. 正式証跡

- Formal Phase 4 run: `34759234728`
- Phase 4 run ID: `p4-34759234728-1`
- Target commit: `c9bc705050b59d227b44e87aa7de22cb42349d51`
- Selected chunk configuration: `chunk700-overlap0`
- Published corpus: `69` articles
- Acceptance dataset: `acceptance-v1`
- Strict verifier: `PHASE4_EXTERNAL_CALLS_EVIDENCE=verified`
- Formal evaluable: `true`
- Shared Ollama performance gate: `true`
- Runtime restore: `restored`
- Runtime end-state configuration: `chunk800-overlap0`（Phase 4開始前のruntime状態へ復元）
- Final Lima state: `aixiac=Stopped`, `poc=Running`, `arbw-poc=Stopped`

Raw Phase 4 evidence is retained on Luna only under the approved evidence contract and is not uploaded as a GitHub Actions artifact.

## 2. 正常系実測

### IF-03

| 項目 | 結果 |
|---|---:|
| Request count | 1,188 |
| Success | 1,188 |
| Failure | 0 |
| p50 | 1,370.795 ms |
| p95 | 1,752.460 ms |
| p99 | 1,937.459 ms |
| Max | 2,176.998 ms |
| Max article total | 50,385.356 ms |
| Percentile method | nearest-rank |

IF-03 timeout候補は、成功要求p99を100 ms単位で切り上げるPhase 4契約に従い、`2,000 ms` とする。

### IF-05

| 項目 | 結果 |
|---|---:|
| Measured requests | 100 |
| Success | 100 |
| Failure | 0 |
| Client E2E p50 | 213.362 ms |
| Client E2E p95 | 255.042 ms |
| Client E2E p99 | 267.502 ms |
| Client E2E max | 276.902 ms |
| Embed p50 | 158.036 ms |
| Embed p95 | 200.328 ms |
| Embed p99 | 213.209 ms |
| Embed max | 219.775 ms |
| non-IF-05 E2E p95 | 63.442 ms |
| Percentile method | nearest-rank |

IF-05 timeout候補はEmbed p99を10 ms単位で切り上げた `220 ms` とする。NFR-PERF-01の2,000 msからnon-IF-05 E2E p95を差し引いて10 ms単位で切り下げた上限は `1,930 ms` であり、`220 ms` は当該上限内である。IF-05 retryは承認済み設計どおり `0` を維持する。

## 3. 障害試験

Phase 4 evidence contractで定義したIF-05 fault injection、IF-03 transient retry comparison、IF-03 non-retryable failureの全証跡はstrict verifierで再集計・検証され、formal runは `PHASE4_EXTERNAL_CALLS_EVIDENCE=verified` で完了した。

この結果は、個々のfailureケースをActionsログの集計値だけで判定したものではなく、Lunaに保持したrequest-level evidenceをstrict verifierが検証した結果を正式根拠とする。

## 4. timeout / retry 判定

| 対象 | Phase 4判定 | 分類 |
|---|---|---|
| IF-03 timeout | `2,000 ms` | 採用値あり |
| IF-03 retry | 採択値なし (`null`) | 追加判断が必要 |
| IF-05 timeout | `220 ms` | 採用値あり |
| IF-05 retry | `0` | 固定条件を再確認 |

IF-03 retryは候補 `0 / 1 / 2` から採択しない。Phase 4契約では、retry候補は一時障害からの復旧率を改善し、かつ「正常時の最大記事処理時間 + retry回数分の一時timeout」がNFR-PERF-03の30秒記事予算内に収まることを同時条件としている。

formal runでは正常時点の `max_article_total_ms` が `50,385.356 ms` で既に30秒を超えているため、retry回数を増やしてこの条件を満たす候補は存在しない。したがってretry値を便宜的に `0`、`1`、`2` のいずれかへ確定せず、未確定理由付きで後続判断へ返す。

## 5. NOPEN-02への反映

本Phase 4で確定・測定できた範囲は次のとおりとする。

- IF-03 timeout初期値案: `2,000 ms`
- IF-03 retry初期値案: **未確定**。30秒記事予算条件を満たす候補なし
- IF-05 timeout初期値案: `220 ms`
- IF-05 retry: `0` を維持

`NOPEN-02` 全体は解決済みにしない。PoC計画で対象外としたIF-01／IF-02／IF-04、同期系の待機／backoff、滞留判定しきい値に加え、IF-03 retryも未解決として後続設計へ引き渡す。

## 6. Phase 5への影響

Phase 5では `chunk700-overlap0` を採用候補としてPoCデータ領域を再構築し、記事投入、受入20クエリ、正常要求100件、異常系を再実行する。

ただし、Phase 4で `max_article_total_ms=50,385.356 ms` が観測されているため、DOPEN-01の最終採択ではNFR-PERF-03の成立見込みを未確認のままPASS扱いしてはならない。Phase 5で再現した結果に基づき、PoC計画の判定規則どおり次のいずれかへ分類する。

- 採用値あり
- 不採用
- 追加実測が必要

要件未達の場合も、本PoC内でNFR値または既存アーキテクチャを変更しない。未達値、原因区間、再現条件、追加判断先を記録して後続判断へ返す。

## 7. 失敗runの扱い

次のrunは正式なPhase 4最終証跡として採用しない。

| Run | 扱い | 理由 |
|---|---|---|
| `34737332860` | 不採用 | Phase 4 runner failure。監査可能な原因診断が不足していた |
| `34746545598` | 不採用 | evidence組立時の `article_id` 契約不整合で失敗 |
| `34750916322` | 不採用 | strict verifierの実行環境不整合でworkflow全体が失敗 |

正式結果は、workflow全体、strict verifier、runtime restore、Lima final-state validationまで成功したrun `34759234728` のみを根拠とする。

## 8. Phase 4完了判定

Phase 4は、承認済みEvidence Contractの正常系・障害系実測を完了し、strict verifierによる独立再集計、runtime restore、VM非干渉確認まで成功した。IF-03 retryについては、採択値がないこと自体をPhase 4の正式結果とし、未確定理由を後続へ引き渡す。

本記録のHuman承認後、Phase 4を完了としPhase 5へ進む。
