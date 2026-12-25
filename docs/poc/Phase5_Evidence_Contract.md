# Phase 5 最終確認 Evidence Contract

## 1. 目的

Phase 5 は、Phase 3 で採用した `chunk700-overlap0` と Phase 4 で確認した外部呼出条件を、同一の最終 run で再現し、PoC の最終判定値を得る。

本 Phase で検索方式、Embedding 生成条件、NFR 閾値、Query/Gold を変更しない。

## 2. 固定入力

- chunk configuration: `chunk700-overlap0`
- search result limit: `5`
- dataset: `acceptance-v1`
- acceptance queries: `20`
- warm-up: `20` requests（合否対象外）
- measured search: `20 queries x 5 rounds = 100 requests`
- IF-05 retry: `0`
- IF-03 retry candidates: `0 / 1 / 2`
- fault matrix: Phase 4 と同一
- NFR-QLT-01: Top-5 `18/20` 以上
- NFR-PERF-01: 正常100要求のうち95件以上が `2,000 ms` 以下、かつ100要求すべて正常終了
- NFR-PERF-03: 記事単位の Embedding + index 完了時間 `30,000 ms` 以下

## 3. 実行順序

1. 現在の runtime DB 状態を snapshot する。
2. WordPress の公開済み通常投稿を Phase 3/4 と同じ安全境界で取得する。
3. runtime DB の PoC 対象外行を一時隔離する。
4. 全 corpus を `chunk700-overlap0` で再生成・再索引する。
5. acceptance20 を warm-up 20 + measured 100 で実検索し、品質と E2E 性能を再測定する。
6. IF-03 / IF-05 の fault injection を Phase 4 と同じケース・反復数で再実行する。
7. timeout / retry 候補を Phase 4 と同じ算出規則で再計算する。
8. DOPEN-01 / DOPEN-02 / NFR-QLT-01 / NFR-PERF-01 / NFR-PERF-03 / NOPEN-02部分について最終分類を生成する。
9. 成否にかかわらず runtime DB を開始前状態へ復元する。
10. `arbw-poc` VM を停止し、Lima 最終状態を検証する。

## 4. 最終分類規則

### DOPEN-01

`chunk700-overlap0` を「採用値あり」とできるのは、次をすべて満たす場合だけとする。

- NFR-QLT-01 PASS
- NFR-PERF-01 PASS
- Phase 2 の1,000記事容量見込みと矛盾しない
- Phase 5 の全 corpus 記事で NFR-PERF-03 PASS

いずれかを満たさない場合、本 PoC 内で別候補へ切り替えず「不採用」とする。実行環境汚染等で正式評価不能の場合だけ「追加実測が必要」とする。

### DOPEN-02

Phase 5 の result limit は Phase 3 で採用した `5` に固定する。Top-5品質と NFR-PERF-01 を同時に満たせば `5` を「採用値あり」とする。正式評価不能の場合は「追加実測が必要」、要件未達なら「不採用」とする。

### NOPEN-02（部分）

- IF-03 timeout: measured IF-03 latency p99 を100 ms単位で切上げ
- IF-03 retry: Phase 4 と同じ `0/1/2` 比較規則。30秒記事予算を満たさない候補は採用しない
- IF-05 timeout: measured Embed p99 を10 ms単位で切上げ、`2,000 - non-IF05 E2E p95` の10 ms単位切下げ上限以内であること
- IF-05 retry: `0`

本 Phase の結果だけで `NOPEN-02` 全体を解決済みにしない。

## 5. Evidence

正式 evidence は Luna ローカルに保持し、Actions artifact へ upload しない。

保持する安全情報は以下に限定する。

- run / commit / dataset / config metadata
- article ID と chunk / embedding 件数
- article 単位 timing
- request ID / Query ID / round / rank / article ID / chunk index
- request / section latency
- fault case / retry count / attempt count / status classification
- Ollama workload observation（loaded model nameのみ）
- restore status / VM state
- 最終判定

次を evidence に含めない。

- Query 本文
- 記事本文、HTML、正規化本文、chunk本文
- URL、title
- vector
- endpoint、DSN
- model digest
- credential / secret / authorization

## 6. Strict verifier

strict verifier は raw request/article/fault evidence から集計値を再計算し、少なくとも以下を検証する。

- target commit / dataset / config / result limit
- 20 warm-up + 100 measured request coverage
- Top-5 hit 数
- NFR-PERF-01 の件数比と p50/p95/p99/max
- IF-03 latency と article 最大時間
- IF-05 timeout候補と上限
- IF-03 fault matrix と retry 判定
- IF-05 fault contract
- final decision classification
- restore `restored`
- shared Ollama performance gate clean
- prohibited evidence key 不在

正式完了条件は `PHASE5_FINAL_EVIDENCE=verified` とする。
