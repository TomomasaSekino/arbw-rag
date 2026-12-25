# ARBW WF-SYNC-01 詳細設計・実装全ID突合（2026-11-16）

状態：**PR #122／#123 のマージで承認済み**。本書は[Workflow詳細設計](../detailed/ARBW_DetailedDesign_Workflow.xlsx) v0.2 を基準とする差分管理資料。**本PRはdocsのみ**。マージによる実装変更・本番同期の許可ではない。

## 1. 正本、優先順位、検証範囲

1. **第一基準**：`docs/design/detailed/ARBW_DetailedDesign_Workflow.xlsx`（v0.2、PR #67承認。対応セルは以下の表の見出しを参照）。
2. **明示的な上書きだけ**：[`ARBW_MACOS_NATIVE_PLATFORM_DESIGN_20261110.md`](ARBW_MACOS_NATIVE_PLATFORM_DESIGN_20261110.md)（2026-11-12オーナー改訂、以下 **Δ10**）、[`ARBW_MULTI_SITE_PUBLIC_REST_DESIGN_20261112.md`](ARBW_MULTI_SITE_PUBLIC_REST_DESIGN_20261112.md)（以下 **Δ12**）、および[`AD-009`](../../02_architecture_decisions.md)。
3. 2026-11-11のPython worker案は2026-11-12の決定で廃止。残った不変条件のみ参照し、**旧workerの設定値やノード構造を現行仕様へ転記しない**。
4. 実装照合対象：`manufacturing/n8n/wf_sync_01_public_rest.json`（57ノード、main時点）、`manufacturing/deploy/deploy_arbw_n8n.py`、`manufacturing/sql/` と migration 0001〜0012 の関数、`manufacturing/tests/`。検索専用WF-SEARCH-01は今回製造対象外だが、WorkbookのWDP/WDECに登場するものは除外せず差分記録する。
5. Δ10/Δ12の**記載のない** ND/CFG/LOCK/WDEC/TR/ERR/RTY 等は現行詳細設計の拘束力を維持する。「初回の1記事計測」および暫定 `candidate_limit=1` は **反復機構の廃止承認ではない**。
6. `PR #121` はNULL番兵のみの部分修正であり、**PR②に吸収しクローズ済み**。ND-SYNC-008復旧の代替にはしない。自動Scheduleは引き続きdisabled。→ PR #132（2026-11-17）で有効化。毎日 01:00 JST。

### 1.1 設計変更を認めるdeltaの原文（限定引用）

| 根拠 | 原文（該当行・節） | 上書きされる範囲 |
|---|---|---|
| Δ10 §B1 | 「初回は手動で1記事だけGET／チャンク／Embedding／DBの処理時間をn8n実行データで計測する」 | 計測時の実行件数。**ND-SYNC-008のLoop Over Itemsを消す根拠ではない** |
| Δ10 §B1 | 「1回の記事数上限は実測後に決める」 | 実運用上限の決定時期。暫定1は最初の計測用 |
| Δ10 §B1 | 「実行中の残時間照合、記事ごとの禁止帯チェック、途中打切りの仕組みは設けない」 | 時刻ベース制御だけを削除 |
| Δ10 §B2 | 「全サイト共通のHTTP Requestノード1つ」／「authentication: none」 | SSH/WP-CLI取得を公開HTTPS RESTへ変更 |
| Δ10 §B3 | 「記事別ST-xx／PH-x状態、lease、所有者照合、heartbeat、冪等性…は継続」 | データ保護条件は撤回しない |
| Δ10 §B4 | 「最初の1記事の工程別計測はn8nの実行データを用いる」 | 計測の保存先・取得方法。工程別時点そのものは残す |
| Δ12「固定サイト一覧と取得ノード」 | 「サイト追加はこの一覧への1行追加のみ」／「account_idは同期の最初にDBのarbw.accountでsiteIdから決める」 | サイト単位ループとDB識別の追加 |
| Δ12「公開記事一覧の完全性」 | 「全ページ取得の成功」および「取得件数と当該サイトのX-WP-Totalの一致」 | IF-01完全性判定を公開REST方式へ置換 |
| Δ12「増分と削除・非公開化」 | 「一覧が不完全な場合は取り込みも除外も行わず」 | 失敗をサイト単位でfail closed、他サイト処理を継続 |
| AD-009 | 「すべてlunaの共有n8nで行う」／「外部Python worker、独立読取サービス、ARBW専用秘密ファイルを作らない」 | 外部runtime/workerを廃止し、秘密はCredentialへ |

## 2. 設計側判断（2026-11-16、PR①で正式化）

以下は**設計の改訂／設計の維持を明示したもの**であって、本PRで実装したという意味ではない。§3の「決定」行の実装対応は**PR②の必須条件**。

| 判定 | 対象ID | 詳細設計の改訂・維持内容 | PR②での検証条件 |
|---|---|---|---|
| (a) **設計維持** | **ND-SYNC-008 / WDEC-06 / CFG-02** | サイト内の候補は `Loop Over Items`、**batch size 1**で1件ずつ最後のResultまで処理し、完了側のみSummarize siteへ流す。Δ10 §B1 の1記事計測・`candidate_limit=1`は**1実行の処理件数上限**であり、処理ループの代替ではない。実測まで上限は1のまま。 | 2件以上の候補で処理の取り違えなし、サイト完了時のみ集計、2サイト間で上限共有 |
| (b) **設計変更** | **LOCK-04** | 全記事期間のロック継続を撤回し、PH-2確定時に解放、`resume_if02_generation`で再取得する現行方式を正式採用。**再取得・owner判定・状態遷移は原子的**、別ownerが保持する場合は**状態を変更せずSKIPPED/ERROR**。根拠：TX単位のDB関数／共有n8nの同時実行数1。 | 別owner取得中・競合・再取得失敗時に旧状態・旧公開・ownerが変化しないことをDB統合CIで確認。既存テストが不十分ならPR②で追加 |
| (c) **設計変更** | **WDEC-04 / CFG-09 / CFG-10** | 外部Voyage API採用に伴いOllama PoC（1800ms、retry未採択）を廃止。**CFG-09=120000ms**、**CFG-10=最大3回試行・間隔5000ms**（n8n HTTP Request標準retry）。**HTTP/接続エラーのみ対象**とし、**応答検証Code失敗はretryしない**。 | `Embedding API`タイムアウト／リトライ3設定を確認。後段`Validate API embeddings`のエラー分岐はretry経路を持たない |
| (d) **設計変更** | **CFG-03 / CFG-04（DOPEN-01）** | `CHUNK_SIZE=1000`文字、`CHUNK_OVERLAP=100`文字を正式採用。Issue #113のEmbedding比較条件（`voyage-4-large`選定）と同じ。 | `Build article chunks`はSYNC_CONFIG経由で上記値を読み、大小関係・チャンク全文網羅を連結テスト |
| (e) **設計変更** | **CFG-05 / CFG-06 / CFG-07 / CFG-08** | IF-01/IF-02とも**timeout=30000ms**、**retry=0**を正式採用（以前の未決定の0読み替えではない）。IF-01不完全は`ingress_failed`、IF-02記事取得失敗はST-04、**次回実行で回収**。 | n8n HTTP取得と異常経路、SQL側ST-04確定・旧世代維持を確認 |
| (f) **設計変更** | **WDP-08** | Δ10/AD-009に従い**外部runtime configを廃止**。非機密値は`deploy_arbw_n8n.py`の**SYNC_CONFIG 1か所**に定義し、`MODEL_SELECTION`と同じdeploy埋込方式とする。Workflow JSONの複数ノードへ数値を直書きしない。秘密はn8n Credentialsのみ。 | 実行時に`SYNC_CONFIG`の一致・検証とノードへの埋込、設定元の重複なしをCIで保証 |
| (g) **設計変更** | **CFG-01 / WDP-11 / WDEC-05** | `mode=initial`を新設**しない**。空DBの`normal`は初回同期と同じ経路を辿る（WDP-11）。初回全件取り込みは手動`normal`実行、件数上限は1記事実測後に決定。 `recovery`専用modeも設けない。 | `Manual context`はnormal、既存作業の再開と空DB初回を同一記事経路で確認 |

### 2.1 追加の設計側判断（2026-11-16／PR #122レビュー R2〜R5）

**技術値・設計判断の帰属はすべて設計側判断（2026-11-16）**。オーナーは技術値の採否判断者として記載しない。以下はPR①で確定する設計内容であり、実装・実機検証の完了を意味しない。

| レビュー | 対象ID | 設計側判断（2026-11-16） | PR②の受入条件 |
|---|---|---|---|
| R2：PH-3/4回復 | ND-SYNC-017/038、RTY-02、WDP-10 | **migration 0012の `arbw.reconcile_if02_generation` で実装済み**：ST-04/05のPH-3/4失敗を受理し、未公開の作業世代を破棄して再取得・再生成する。旧公開世代と検索抑止は維持 | PH-3回復は既存CIあり。**PH-4のTX07失敗→次回新世代公開をCIで追加実証**。R2の回復専用migration 0013は作成しない |
| R3：一体DB処理 | ND-SYNC-009/010 | 記事ID確定と排他取得を`begin_if02_article`の**1関数・1 transaction**で実行する構成を正式採択 | 原子的な取得／競合時無変更をDB統合CIで確認 |
| R3：仮分類 | ND-SYNC-013/014、CT-03/05 | `Build candidates`でのlock前分類は**仮分類**。lock取得後、DB関数が行ロック下で最終判定する。異なる場合は状態不変更で`SKIPPED`／`ERROR` | 分類競合・状態不一致で旧公開とowner不変の連結／DB統合CI |
| R3：記事記録 | ND-SYNC-028/036/039、CT-10、LOG-01 | 記事結果・安全ログは各DB transaction関数が`article_state`と`event_log`へ記録。独立Postgresログノード不要。`Result *`はrun集計のみ | `UPDATED / EXCLUDED / SKIPPED / ERROR / EMPTY / DEFERRED`の**全6 outcomeでevent_logが各1行**。欠落があればmigration 0013で補完 |
| R3：異常分類 | ND-SYNC-033/034、WDP-07、ERR-07/11 | 段階別`Mark * failure`→`record_safe_candidate_failure`を正式採択。**記事ループの全HTTP/Code/Postgresノードにエラー出力**。サイト単位（Resolve account〜Finish sync run）失敗はrunを`finish_sync_run_guarded(...,'FAILURE',...)`で閉じ、次サイトへ進む | 未捕捉の記事例外ゼロ。runの`RUNNING`取り残しゼロ。開始前エラーも含めサイト失敗を安全に記録・終了する構造をCIで確認 |
| R3：再対象化 | TR-13 | 旧baselineとsuppressionを作業中維持し、**TX07成功時のみ解除**する詳細設計の安全策を正式採択。上位Function TR-13はこの仕様に合わせる | 公開失敗時の旧公開と抑止維持、成功後の解除をDB統合CI |
| R4：stale回収 | TR-14、LOCK-06、CFG-14、RTY-01 | **CFG-14は未設定**。自動ロック奪取は無効、詳細設計の条件付き規定動作に**一致**。閾値未採用を理由に自動回収しない | 意図せぬ自動奪取なし。管理者手動回収と区別 |
| R4：heartbeat | LOCK-07 | CFG-14未設定中はheartbeat機構を実装しない。CFG-14を採用する場合には**heartbeatを同時に必須実装** | 未設定状態で滞留判定だけ動作しないことを検証 |
| R4：手動回収 | LOCK-08、ERR-10 | 停止・timeoutに残された`RUNNING` runとlockは管理者が手動で回収 | PR②runbook：RUNNING run・残存lock・ST/PHを**確認SQL**で照会、owner一致を条件に解放しrunをFAILUREで終端する**回収SQL**、`event_log`へ安全に記録。自動奪取なし |
| R4：cleanup | ND-SYNC-040 | 初期リリースは旧世代cleanupを**実装しない**。旧世代は`current_generation_id`から外れ検索対象外。容量を運用監視 | 旧公開世代保護と検索対象外化を確認。運用で容量監視 |
| R4：検索WF残作業 | WDP-02、WDEC-02 | `WF-SEARCH-01`は**設計上必須・未製造**。今回のWF-SYNC-01突合／PR②とは**別の製造残作業**として追跡。削除・不要扱い禁止 | 独立の製造・テスト・レビューの残タスクとして明記 |

**R5の変更範囲（PR #123設計側再判断を反映）**：PH-3/4復旧はmigration 0012で実装済みであり、**回復専用0013は不要**。0013を作るのは、R3のDB統合CIで6 outcomeのevent_log不足が実際に確認された場合、またはPH-4復旧CIが失敗した場合のみとする。MODEL_SELECTION、Schedule disabled、candidate_limit=1を維持。

**禁止事項**：PR①のマージまではPR②の製造を行わない。§2で設計側判断を確定した範囲を超える独断の設計変更を行わない。1記事の時間計測・必要なmigrate以外の実機実行（本番sync／自動Schedule活性化を含む）は本突合作業終了まで行わない。

## 3. 全ID突合表（詳細設計 v0.2 を基準）

**区分は次の4種だけ**：①「一致」（実装ノード名／SQL関数名）、②「delta変更済」（根拠に原文引用があるΔ10/Δ12/AD-009の項目）、③「決定」（§2の**設計側判断（2026-11-16）**で変更・維持内容が確定した項目）、④「未判断」（判断がない不一致。**本レビューで0件**）。`一致`は記載した責務の対応を意味し、**ワークフロー全体の正常動作や結合テスト合格は主張しない**。セル位置はxlsx内のシート名と行番号。

### 設計方針（WDP/WDEC）

| ID | xlsx参照 | 区分 | 根拠・実装名 | 突合判定・PR②での扱い |
|---|---|---|---|---|
| WDP-01 | 01_設計方針!A6 | **一致** | wf_sync_01_public_rest.json / Site Loop | 同期は単一Workflowに集約 |
| WDP-02 | 01_設計方針!A7 | **決定** | R4：WF-SEARCH-01は設計として必須のまま未製造 | WF-SYNC-01突合の範囲外。**独立の製造残作業**として追跡 |
| WDP-03 | 01_設計方針!A8 | **決定** | §2(a)：記事単位の成功・失敗と逐次処理は維持 | Site Loopとは別の記事Loop必須 |
| WDP-04 | 01_設計方針!A9 | **一致** | arbw.publish_tx07_verified | 公開は完了条件一致まで保持 |
| WDP-05 | 01_設計方針!A10 | **一致** | arbw.finish_if02_article / arbw.publish_tx07_verified | ST/PH/PUBと旧世代を分離 |
| WDP-06 | 01_設計方針!A11 | **一致** | arbw.begin_if02_article | article単位ロックとowner確認 |
| WDP-07 | 01_設計方針!A12 | **決定** | R3：分散 `Mark * failure` + DB安全記録を正式採用 | 記事内全エラー出力・サイトrun FAILURE終端化。1320同様のRUNNING残留を0件 |
| WDP-08 | 01_設計方針!A13 | **決定** | §2(f)：外部runtime config廃止。deployのSYNC_CONFIG一か所 | 秘密はn8n Credentials。Codeノード内定数を移動 |
| WDP-09 | 01_設計方針!A14 | **一致** | Codeノード・SQLの最小結果、n8n Credential | 資格情報・本文・vectorを業務ログに記録しない |
| WDP-10 | 01_設計方針!A15 | **一致** | 0012の `reconcile_if02_generation` にPH-3/4再構築経路あり | TX07失敗後の再公開を新規CIで確認 |
| WDP-11 | 01_設計方針!A16 | **決定** | §2(g)：初回もnormalで同一路径 | mode=initialなし、空DBのnormalから初回GET |
| WDP-12 | 01_設計方針!A17 | **一致** | 専用状態UI／WF-STATUS-01なし | n8n実行画面・DB照会 |
| WDP-13 | 01_設計方針!A18 | **決定** | §2(c)/(d)/(e)：未採択値を明示採択に置換 | 1000/100、30s/0、120s/3回を設計側判断（2026-11-16）として採択 |
| WDEC-01 | 01_設計方針!A19 | **delta変更済** | Δ10 §B1/Δ12：手動計測・マルチサイト・停止Schedule | Daily 01:00 JST(disabled) / Manual start / Site Loop |
| WDEC-02 | 01_設計方針!A20 | **決定** | R4：WF-SEARCH-01は独立検索Workflowとして設計上必須、現状未製造 | 本PRでは実装せず**検索Workflowを独立製造残作業として明示** |
| WDEC-03 | 01_設計方針!A21 | **一致** | arbw.begin_if02_article / owner_token一致解放 | DB一意制約、owner限定 |
| WDEC-04 | 01_設計方針!A22 | **決定** | §2(c)：Voyage API retry（120s・最大3回／5s） | Ollama PoC採択値なしを置換 |
| WDEC-05 | 01_設計方針!A23 | **決定** | §2(g)：initial廃止、空DBのnormalで初回 | Manual context |
| WDEC-06 | 01_設計方針!A24 | **決定** | §2(a)：Loop Over Items／batch size 1維持 | PR②で記事ループを実装へ復旧 |
| WDEC-07 | 01_設計方針!A25 | **一致** | WF-STATUS-01を作成しない | 既存n8n実行画面・DB照会 |

### 同期ノード（ND-SYNC）

| ID | xlsx参照 | 区分 | 根拠・実装名 | 突合判定・PR②での扱い |
|---|---|---|---|---|
| ND-SYNC-001 | 03_SYNCノード!A6 | **delta変更済** | Δ10 §B1：毎日01:00 JST（手動承認までdisabled） | Daily 01:00 JST → Scheduled context |
| ND-SYNC-002 | 03_SYNCノード!A7 | **決定** | §2(g)：initial不採用 | Manual start / ARBW Run Webhook → Manual context。手動normalのみ |
| ND-SYNC-003 | 03_SYNCノード!A8 | **delta変更済** | Δ12「サイト識別とDDL境界」：サイト単位ID | Site registry（site別execution_id）/ Manual context / Scheduled context |
| ND-SYNC-004 | 03_SYNCノード!A9 | **一致** | Start sync run → arbw.sync_run | サイトごとの開始記録、Record site context併用 |
| ND-SYNC-005 | 03_SYNCノード!A10 | **delta変更済** | Δ10 §B2「認証なし・HTTPS REST GET」／Δ12「全ページ取得」 | Shared WP GET / Validate complete listing |
| ND-SYNC-006 | 03_SYNCノード!A11 | **delta変更済** | Δ12「DBの記事ごとのmodified_gmtと照合」 | Read known articles → sync_known_articles.sql（account_id単位） |
| ND-SYNC-007 | 03_SYNCノード!A12 | **delta変更済** | Δ12「一覧が完全な場合のみDBと比較」 | Build candidates。候補上限と番兵を設ける |
| ND-SYNC-008 | 03_SYNCノード!A13 | **決定** | §2(a)：詳細設計維持 | **記事Loop Over Itemsなし**。PR②で記事1件単位ループ・完了出口へ復旧 |
| ND-SYNC-009 | 03_SYNCノード!A14 | **決定** | R3：記事識別子確定・排他を `arbw.begin_if02_article` 1関数・1 transactionに統合 | 原子性をDB統合CIで検証 |
| ND-SYNC-010 | 03_SYNCノード!A15 | **決定** | R3：`arbw.begin_if02_article` による原子的lock取得を採用 | 識別と排他取得が同一transaction、所有者競合時は無変更 |
| ND-SYNC-011 | 03_SYNCノード!A16 | **一致** | Check IF02 owner / Owner route / Exclusion owner route | owner_token・outcome_codeの分岐 |
| ND-SYNC-012 | 03_SYNCノード!A17 | **一致** | arbw.begin_if02_article（event_log）/ Result skipped | ロック競合時のSKIPPED |
| ND-SYNC-013 | 03_SYNCノード!A18 | **決定** | R3：`Build candidates` はlock前の仮分類、最終判定はlock取得後のDB関数 | 状態不一致は無変更のSKIPPED/ERROR。PR②連結＋DB CI |
| ND-SYNC-014 | 03_SYNCノード!A19 | **決定** | R3：仮分類に基づく `Candidate route` を採用、最終判定はDBの行ロック下 | 仮分類と最新DB状態の不一致を無変更で処理するCI |
| ND-SYNC-015 | 03_SYNCノード!A20 | **一致** | TX08 suppress out of scope → arbw.tx08_suppress_out_of_scope | 抑止を先行 |
| ND-SYNC-016 | 03_SYNCノード!A21 | **一致** | TX09 finalize out of scope → arbw.tx09_finalize_out_of_scope | 除外確定 |
| ND-SYNC-017 | 03_SYNCノード!A22 | **一致** | 0012の `reconcile_if02_generation` がPH-3/4失敗を再取得へ戻す | PH-3既存CI、PH-4新規CIで検証 |
| ND-SYNC-018 | 03_SYNCノード!A23 | **一致** | Begin IF02 article → arbw.begin_if02_article | ST-02/PH-1の処理着手（ND009/010の関数一体化をR3で採択） |
| ND-SYNC-019 | 03_SYNCノード!A24 | **delta変更済** | Δ10 §B2：公開REST、Credential不要 | Prepare shared article GET / Shared article GET / Parse article snapshot |
| ND-SYNC-020 | 03_SYNCノード!A25 | **一致** | Finish IF02 article → arbw.finish_if02_article | PH-2へ確定、LOCK-04は§2(b)の新仕様 |
| ND-SYNC-021 | 03_SYNCノード!A26 | **一致** | Build article chunks（前半） | HTML正規化・構造化 |
| ND-SYNC-022 | 03_SYNCノード!A27 | **決定** | §2(d)/(f)：1000文字・100重なり、SYNC_CONFIGへ | Build article chunks（後半）の定数をPR②で外部化 |
| ND-SYNC-023 | 03_SYNCノード!A28 | **一致** | Commit TX05 chunks → arbw.commit_tx05_chunks | 全chunk確定・PH-3 |
| ND-SYNC-024 | 03_SYNCノード!A29 | **決定** | §2(c)：Voyage HTTP timeout=120000ms、3回・5秒 | Embedding API（HTTP Request） |
| ND-SYNC-025 | 03_SYNCノード!A30 | **一致** | Validate API embeddings | 件数／順序／次元／有限値の検証。Code失敗はretry対象外 |
| ND-SYNC-026 | 03_SYNCノード!A31 | **一致** | Commit TX06 embeddings → arbw.commit_tx06_embeddings | 全vectorをPH-4まで同時確定 |
| ND-SYNC-027 | 03_SYNCノード!A32 | **一致** | Publish TX07 verified → arbw.publish_tx07_verified | 世代公開切替・旧世代保護 |
| ND-SYNC-028 | 03_SYNCノード!A33 | **決定** | R3：記事結果を各transaction関数内の `article_state` + `event_log` に永続化 | `Result *` はrun集計用。全6 outcomeのevent_log各1行CI、欠落は0013 |
| ND-SYNC-029 | 03_SYNCノード!A34 | **一致** | arbw.finish_if02_article / arbw.record_safe_candidate_failure / Release failed exclusion | owner_token一致のロック解放をDB関数内で実施 |
| ND-SYNC-030 | 03_SYNCノード!A35 | **決定** | §2(a)：記事Loop内部のResult→記事単位集約 | 現行Summarize siteは候補ループ未接続。PR②で全候補終了後のみ集約 |
| ND-SYNC-031 | 03_SYNCノード!A36 | **一致** | Finish sync run → arbw.finish_sync_run_guarded | 同期run終了 |
| ND-SYNC-032 | 03_SYNCノード!A37 | **一致** | Confirm site result / Done | サイト単位結果とWebhook最終集約 |
| ND-SYNC-033 | 03_SYNCノード!A38 | **決定** | R3：段階別 `Mark * failure` → `record_safe_candidate_failure` を採用 | 記事ループ全HTTP/Code/Postgresにエラー出力。サイト失敗はFAILURE終端化 |
| ND-SYNC-034 | 03_SYNCノード!A39 | **決定** | R3：段階ごとのDB安全処理で未確定作業を破棄・保持 | 原子transactionと旧公開保持、全例外を分岐で収束させる |
| ND-SYNC-035 | 03_SYNCノード!A40 | **一致** | Record safe candidate failure → arbw.record_safe_candidate_failure | 記事単位失敗確定（ST-04／failed_phase） |
| ND-SYNC-036 | 03_SYNCノード!A41 | **決定** | R3：独立ログノードではなく各transaction関数内の `event_log` に記録 | UPDATED/EXCLUDED/SKIPPED/ERROR/EMPTY/DEFERRED各1行をCIで保証 |
| ND-SYNC-037 | 03_SYNCノード!A42 | **一致** | Resume IF02 generation → arbw.resume_if02_generation | ST-04/05の再実行と状態遷移 |
| ND-SYNC-038 | 03_SYNCノード!A43 | **一致** | 0012の `reconcile_if02_generation` で未公開世代を破棄・PH-1再取得 | 旧公開維持とTX07失敗復旧をDB統合CI |
| ND-SYNC-039 | 03_SYNCノード!A44 | **決定** | R3：独立Postgres nodeでなくDB transaction内のsafe `event_log` を正式採用 | 各outcome1行、二重記録・欠落をDB統合CIで検証 |
| ND-SYNC-040 | 03_SYNCノード!A45 | **決定** | R4：初期リリースでは旧世代cleanupを製造しない | 旧世代は`current_generation_id`から外れ検索されない。容量は運用監視 |
| ND-SYNC-041 | 03_SYNCノード!A46 | **delta変更済** | Δ10 §B2：再照合も公開REST GET | Request fresh article read / Shared article GET / Parse article snapshot（PH-3/4障害はR2でPH-1再取得に決定） |

### ノード間データ契約（CT）

| ID | xlsx参照 | 区分 | 根拠・実装名 | 突合判定・PR②での扱い |
|---|---|---|---|---|
| CT-01 | 06_ノード間契約!A6 | **delta変更済** | Δ12「account_idをsiteIdからDB解決」 | Site registry / Start sync run：サイト固有execution_id・account_id |
| CT-02 | 06_ノード間契約!A7 | **delta変更済** | Δ12「_fields=id,modified_gmt」 | Shared WP GET → Validate complete listing（公開RESTのInventoryItem） |
| CT-03 | 06_ノード間契約!A8 | **決定** | R3：候補はlock前の仮分類、最終の記事ID/状態はDB関数で検査 | 差分不一致は状態変更なしSKIPPED/ERROR。連結テスト |
| CT-04 | 06_ノード間契約!A9 | **一致** | Begin IF02 article / Check IF02 owner | article_id／owner_token／outcome_code |
| CT-05 | 06_ノード間契約!A10 | **決定** | R3：`Build candidates`/`Candidate route` の仮判断＋DB原子最終判断 | 行ロック下で再検証、race時無変更をDB CI確認 |
| CT-06 | 06_ノード間契約!A11 | **delta変更済** | Δ10 §B2：RESTによる本文取得 | Parse article snapshot / Finish IF02 article |
| CT-07 | 06_ノード間契約!A12 | **一致** | Build article chunks | normalized_text／article metadata |
| CT-08 | 06_ノード間契約!A13 | **決定** | §2(d)/(f)：chunk size・overlapはSYNC_CONFIG | Build article chunksのchunks[] |
| CT-09 | 06_ノード間契約!A14 | **一致** | Validate API embeddings | 順序・同条件vectorの集合 |
| CT-10 | 06_ノード間契約!A15 | **決定** | R3：`Result *`はrun集計、DB記事結果は`article_state`と`event_log` | 全6 outcomeでevent_log各1行。必要な補完は0013 |

### 状態遷移（TR）

| ID | xlsx参照 | 区分 | 根拠・実装名 | 突合判定・PR②での扱い |
|---|---|---|---|---|
| TR-01 | 07_状態更新順序!A6 | **一致** | arbw.begin_if02_article | 記事新規作成とstate生成の原子性 |
| TR-02 | 07_状態更新順序!A7 | **一致** | arbw.begin_if02_article / arbw.finish_if02_article | 更新作業でも旧公開を保持 |
| TR-03 | 07_状態更新順序!A8 | **一致** | arbw.begin_if02_article | ST-02 / PH-1 |
| TR-04 | 07_状態更新順序!A9 | **一致** | arbw.finish_if02_article | generation_work／PH-2原子commit |
| TR-05 | 07_状態更新順序!A10 | **一致** | arbw.commit_tx05_chunks | metadata/chunk／PH-3原子commit |
| TR-06 | 07_状態更新順序!A11 | **一致** | arbw.commit_tx06_embeddings | embedding／PH-4原子commit |
| TR-07 | 07_状態更新順序!A12 | **一致** | arbw.publish_tx07_verified | 公開世代／ST-03・PUB-02同時確定 |
| TR-08 | 07_状態更新順序!A13 | **一致** | arbw.record_safe_candidate_failure / arbw.finish_if02_article(...,'failed') | ST-04／failed_phase。ND033の分散分類はR3で採択、全例外の捕捉CI必須 |
| TR-09 | 07_状態更新順序!A14 | **一致** | arbw.resume_if02_generation | ST-04→ST-05 |
| TR-10 | 07_状態更新順序!A15 | **一致** | arbw.resume_if02_generation | ST-05→ST-02 |
| TR-11 | 07_状態更新順序!A16 | **一致** | arbw.tx08_suppress_out_of_scope / arbw.tx09_finalize_out_of_scope | 公開記事の対象外化 |
| TR-12 | 07_状態更新順序!A17 | **一致** | arbw.tx08_suppress_out_of_scope / arbw.tx09_finalize_out_of_scope | 未公開記事の対象外化 |
| TR-13 | 07_状態更新順序!A18 | **決定** | R3：詳細設計の安全策を採択（再対象化中は旧抑止・baseline保持） | TX07正常commitで初めて抑止解除。上位Function TR-13は追従する前提 |
| TR-14 | 07_状態更新順序!A19 | **一致** | R4：CFG-14未設定時は自動奪取しない（詳細設計の条件付き規定動作） | ST-04/05等の通常回収とは区別。滞留lockは管理者手順 |

### 異常分類（ERR）

| ID | xlsx参照 | 区分 | 根拠・実装名 | 突合判定・PR②での扱い |
|---|---|---|---|---|
| ERR-01 | 08_異常処理!A6 | **delta変更済** | Δ10 §B2/Δ12「一覧が不完全なら失敗」 | Shared WP GET / Shared article GETのHTTP失敗をfail closed |
| ERR-02 | 08_異常処理!A7 | **delta変更済** | Δ10 §B2「SSH/WP-CLI→公開REST」 | WP-CLI実行失敗分類をREST取得異常に置換 |
| ERR-03 | 08_異常処理!A8 | **決定** | §2(e)：IF02 retry=0の正式採択 | Mark article read failure / Record safe candidate failure：次回回収 |
| ERR-04 | 08_異常処理!A9 | **一致** | Mark TX05 failure / Record safe candidate failure | chunk失敗は旧公開維持 |
| ERR-05 | 08_異常処理!A10 | **決定** | §2(c)：Voyage HTTP retry3、検証失敗はretryしない | Embedding API / Validate API embeddings / Mark TX06 failure |
| ERR-06 | 08_異常処理!A11 | **一致** | Mark TX07 failure / Mark exclusion failure / Release failed exclusion | 旧公開・検索抑止を保持 |
| ERR-07 | 08_異常処理!A12 | **決定** | R3：分散`Mark * failure`とサイト単位FAILURE終端化を採択 | 記事内全Postgres/HTTP/Codeエラー出力、サイト失敗はrunを閉じ次サイトへ |
| ERR-10 | 08_異常処理!A15 | **決定** | R4：n8n停止・timeout時の残留RUNNING/lockは管理者の手動回収 | PR②runbook：RUNNING/lock/ST・PH照会→owner一致解除→FAILURE終端→event_log |
| ERR-11 | 08_異常処理!A16 | **決定** | R3：段階別 `Mark * failure` → DB安全確定を採用 | 全失敗出力を接続。部分更新・RUNNING取り残しなしを連結CI |

### ロック／再実行（LOCK/RTY）

| ID | xlsx参照 | 区分 | 根拠・実装名 | 突合判定・PR②での扱い |
|---|---|---|---|---|
| LOCK-01 | 09_再実行・排他!A6 | **一致** | Build candidates / arbw.begin_if02_article | 記事識別子を解決 |
| LOCK-02 | 09_再実行・排他!A7 | **一致** | arbw.begin_if02_article | DB一意制約による原子排他取得 |
| LOCK-03 | 09_再実行・排他!A8 | **一致** | Check IF02 owner / Result skipped / arbw.begin_if02_article | 競合時の状態不変更とskip |
| LOCK-04 | 09_再実行・排他!A9 | **決定** | §2(b)：PH-2確定後解放→resume_if02_generationで原子再取得 | 別owner保有なら無変更SKIPPED/ERROR。統合CIが必須 |
| LOCK-05 | 09_再実行・排他!A10 | **一致** | arbw.finish_if02_article / arbw.record_safe_candidate_failure | owner_token一致で解放 |
| LOCK-06 | 09_再実行・排他!A11 | **一致** | R4：CFG-14未設定の詳細設計に従い自動奪取無効 | 閾値を勝手に採用せず、管理者手動回収のみ |
| LOCK-07 | 09_再実行・排他!A12 | **決定** | R4：CFG-14未設定中はheartbeat実装しない | 滞留判定機能を導入する時点でheartbeat実装必須 |
| LOCK-08 | 09_再実行・排他!A13 | **決定** | R4：残留run/lockは管理者の承認付きSQLで手動回収 | PR②runbook：RUNNING/lock/ST・PH確認、owner限定解放、FAILURE記録、event_log |
| RTY-01 | 09_再実行・排他!A14 | **一致** | R4：CFG-14未設定では自動奪取なし（詳細設計の条件付き規定動作） | 通常の再実行候補判定を維持、滞留lockは手動 |
| RTY-02 | 09_再実行・排他!A15 | **一致** | 0012の `reconcile_if02_generation` がPH-3/4を初めからやり直す | PH-4失敗→再取得→次回公開をDB統合CI |
| RTY-03 | 09_再実行・排他!A16 | **一致** | arbw.commit_tx05_chunks / arbw.commit_tx06_embeddings / arbw.publish_tx07_verified | 原子DB関数・世代スイッチで冪等性維持 |
| RTY-04 | 09_再実行・排他!A17 | **決定** | §2(c)/(e)：IF01/02 retry0、Voyage HTTPのみ3回 | Codeの応答検証失敗にはretryしない |
| RTY-05 | 09_再実行・排他!A18 | **一致** | Read known articles / Build candidates | 内部ST-04/05を毎回回収候補に含める（stale例外はRTY01） |

### 設定（CFG）

| ID | xlsx参照 | 区分 | 根拠・実装名 | 突合判定・PR②での扱い |
|---|---|---|---|---|
| CFG-01 | 10_設定・Secret!A6 | **決定** | §2(g)：mode=initialを追加せずnormal専用 | Manual context / Site registry |
| CFG-02 | 10_設定・Secret!A7 | **決定** | §2(a)：Loop Over Items batch size 1 | サイト合算candidate_limitとは別の構造 |
| CFG-03 | 10_設定・Secret!A8 | **決定** | §2(d)：CHUNK_SIZE=1000 | SYNC_CONFIGから注入、Issue #113採択値 |
| CFG-04 | 10_設定・Secret!A9 | **決定** | §2(d)：CHUNK_OVERLAP=100 | SYNC_CONFIGから注入、Issue #113採択値 |
| CFG-05 | 10_設定・Secret!A10 | **決定** | §2(e)：IF01_TIMEOUT_MS=30000 | Shared WP GET |
| CFG-06 | 10_設定・Secret!A11 | **決定** | §2(e)：IF01_RETRY_COUNT=0 | Shared WP GET。取得不完全はingress_failed |
| CFG-07 | 10_設定・Secret!A12 | **決定** | §2(e)：IF02_TIMEOUT_MS=30000 | Shared article GET |
| CFG-08 | 10_設定・Secret!A13 | **決定** | §2(e)：IF02_RETRY_COUNT=0 | Shared article GET。次回回収 |
| CFG-09 | 10_設定・Secret!A14 | **決定** | §2(c)：IF03_TIMEOUT_MS=120000 | Embedding API |
| CFG-10 | 10_設定・Secret!A15 | **決定** | §2(c)：最大3回、5000ms間隔 | Embedding API。検証Codeはretryなし |
| CFG-14 | 10_設定・Secret!A19 | **一致** | R4：STALLED_THRESHOLDは未設定のまま（詳細設計の規定動作） | 自動奪取/heartbeat無効。管理者回収の手順はPR② |
| CFG-15 | 10_設定・Secret!A20 | **一致** | Read active embedding condition / Prepare API embeddings | ACTIVE model/revision/dimensionsの照合 |

### 計測・ログ（MEAS/LOG）

| ID | xlsx参照 | 区分 | 根拠・実装名 | 突合判定・PR②での扱い |
|---|---|---|---|---|
| MEAS-01 | 11_ログ・測定点!A6 | **delta変更済** | Δ10 §B4「1記事の工程別計測はn8nの実行データを用いる」 | Build candidates等の実行時刻。本文は記録禁止 |
| MEAS-02 | 11_ログ・測定点!A7 | **delta変更済** | Δ10 §B4「ノード開始時刻・実行時間」 | Commit TX05 chunksの実行データ |
| MEAS-03 | 11_ログ・測定点!A8 | **delta変更済** | Δ10 §B4「ノード開始時刻・実行時間」 | Commit TX06 embeddings / Publish TX07 verifiedの実行データ |
| MEAS-04 | 11_ログ・測定点!A9 | **delta変更済** | Δ10 §B4「ノード開始時刻・実行時間」 | TX08 suppress out of scopeの実行データ |
| LOG-01 | 11_ログ・測定点!A14 | **決定** | R3：結果・安全ログをDB transaction内に原子的記録 | `Result *`は集計用。6 outcomeそれぞれevent_log1行テスト |
| LOG-02 | 11_ログ・測定点!A15 | **一致** | Start sync run / Finish sync run | sync_runに実行単位の結果・カウンタを記録 |
| LOG-03 | 11_ログ・測定点!A16 | **一致** | arbw.begin_if02_article（lock_skipped）/ Result skipped | skipを異常扱いしない |

## 4. 旧「未判断」31件の設計側判断（2026-11-16）と実装残作業

**未判断：0件。** 初回突合で未判断だった31 IDは、[PR #122 レビュー R2〜R5](https://github.com/TomomasaSekino/ARBW/pull/122#issuecomment-6905543153)の**設計側判断（2026-11-16）**により全件方針が確定した。**実装済みとは異なる**。§3の全ID表も同じ区分・判断に変更済み。

| 旧未判断ID | 新区分 | 設計側判断（2026-11-16） | PR②等の実施・検証先 |
|---|---|---|---|
| WDP-02 | **決定** | R4：WF-SEARCH-01は設計として必須のまま未製造 | WF-SYNC-01突合の範囲外。**独立の製造残作業**として追跡 |
| WDP-07 | **決定** | R3：分散 `Mark * failure` + DB安全記録を正式採用 | 記事内全エラー出力・サイトrun FAILURE終端化。1320同様のRUNNING残留を0件 |
| WDP-10 | **一致** | 0012の `reconcile_if02_generation` にPH-3/4再構築経路あり | TX07失敗後の再公開を新規CIで確認 |
| WDEC-02 | **決定** | R4：WF-SEARCH-01は独立検索Workflowとして設計上必須、現状未製造 | 本PRでは実装せず**検索Workflowを独立製造残作業として明示** |
| ND-SYNC-009 | **決定** | R3：記事識別子確定・排他を `arbw.begin_if02_article` 1関数・1 transactionに統合 | 原子性をDB統合CIで検証 |
| ND-SYNC-010 | **決定** | R3：`arbw.begin_if02_article` による原子的lock取得を採用 | 識別と排他取得が同一transaction、所有者競合時は無変更 |
| ND-SYNC-013 | **決定** | R3：`Build candidates` はlock前の仮分類、最終判定はlock取得後のDB関数 | 状態不一致は無変更のSKIPPED/ERROR。PR②連結＋DB CI |
| ND-SYNC-014 | **決定** | R3：仮分類に基づく `Candidate route` を採用、最終判定はDBの行ロック下 | 仮分類と最新DB状態の不一致を無変更で処理するCI |
| ND-SYNC-017 | **一致** | 0012の `reconcile_if02_generation` がPH-3/4失敗を再取得へ戻す | PH-3既存CI、PH-4新規CIで検証 |
| ND-SYNC-028 | **決定** | R3：記事結果を各transaction関数内の `article_state` + `event_log` に永続化 | `Result *` はrun集計用。全6 outcomeのevent_log各1行CI、欠落は0013 |
| ND-SYNC-033 | **決定** | R3：段階別 `Mark * failure` → `record_safe_candidate_failure` を採用 | 記事ループ全HTTP/Code/Postgresにエラー出力。サイト失敗はFAILURE終端化 |
| ND-SYNC-034 | **決定** | R3：段階ごとのDB安全処理で未確定作業を破棄・保持 | 原子transactionと旧公開保持、全例外を分岐で収束させる |
| ND-SYNC-036 | **決定** | R3：独立ログノードではなく各transaction関数内の `event_log` に記録 | UPDATED/EXCLUDED/SKIPPED/ERROR/EMPTY/DEFERRED各1行をCIで保証 |
| ND-SYNC-038 | **一致** | 0012の `reconcile_if02_generation` で未公開世代を破棄・PH-1再取得 | 旧公開維持とTX07失敗復旧をDB統合CI |
| ND-SYNC-039 | **決定** | R3：独立Postgres nodeでなくDB transaction内のsafe `event_log` を正式採用 | 各outcome1行、二重記録・欠落をDB統合CIで検証 |
| ND-SYNC-040 | **決定** | R4：初期リリースでは旧世代cleanupを製造しない | 旧世代は`current_generation_id`から外れ検索されない。容量は運用監視 |
| CT-03 | **決定** | R3：候補はlock前の仮分類、最終の記事ID/状態はDB関数で検査 | 差分不一致は状態変更なしSKIPPED/ERROR。連結テスト |
| CT-05 | **決定** | R3：`Build candidates`/`Candidate route` の仮判断＋DB原子最終判断 | 行ロック下で再検証、race時無変更をDB CI確認 |
| CT-10 | **決定** | R3：`Result *`はrun集計、DB記事結果は`article_state`と`event_log` | 全6 outcomeでevent_log各1行。必要な補完は0013 |
| TR-13 | **決定** | R3：詳細設計の安全策を採択（再対象化中は旧抑止・baseline保持） | TX07正常commitで初めて抑止解除。上位Function TR-13は追従する前提 |
| TR-14 | **一致** | R4：CFG-14未設定時は自動奪取しない（詳細設計の条件付き規定動作） | ST-04/05等の通常回収とは区別。滞留lockは管理者手順 |
| ERR-07 | **決定** | R3：分散`Mark * failure`とサイト単位FAILURE終端化を採択 | 記事内全Postgres/HTTP/Codeエラー出力、サイト失敗はrunを閉じ次サイトへ |
| ERR-10 | **決定** | R4：n8n停止・timeout時の残留RUNNING/lockは管理者の手動回収 | PR②runbook：RUNNING/lock/ST・PH照会→owner一致解除→FAILURE終端→event_log |
| ERR-11 | **決定** | R3：段階別 `Mark * failure` → DB安全確定を採用 | 全失敗出力を接続。部分更新・RUNNING取り残しなしを連結CI |
| LOCK-06 | **一致** | R4：CFG-14未設定の詳細設計に従い自動奪取無効 | 閾値を勝手に採用せず、管理者手動回収のみ |
| LOCK-07 | **決定** | R4：CFG-14未設定中はheartbeat実装しない | 滞留判定機能を導入する時点でheartbeat実装必須 |
| LOCK-08 | **決定** | R4：残留run/lockは管理者の承認付きSQLで手動回収 | PR②runbook：RUNNING/lock/ST・PH確認、owner限定解放、FAILURE記録、event_log |
| RTY-01 | **一致** | R4：CFG-14未設定では自動奪取なし（詳細設計の条件付き規定動作） | 通常の再実行候補判定を維持、滞留lockは手動 |
| RTY-02 | **一致** | 0012の `reconcile_if02_generation` がPH-3/4を初めからやり直す | PH-4失敗→再取得→次回公開をDB統合CI |
| CFG-14 | **一致** | R4：STALLED_THRESHOLDは未設定のまま（詳細設計の規定動作） | 自動奪取/heartbeat無効。管理者回収の手順はPR② |
| LOG-01 | **決定** | R3：結果・安全ログをDB transaction内に原子的記録 | `Result *`は集計用。6 outcomeそれぞれevent_log1行テスト |

### 4.1 リリース前にCIが証明すること（未実証は完了と記さない）

- **R2の訂正（設計側判断、PR #123）**：旧0011の定義を参照した誤認。migration 0012でPH-3/4再構築は実装済み。PH-3の既存CIに加えPH-4のTX07失敗→次回公開成功をDB統合CIで確認。**回復専用migration 0013は作成しない**。
- **R3の結果証跡（PR #123で実測）**：DB統合CI [Run #43797918731](https://github.com/TomomasaSekino/ARBW/actions/runs/43797918731)で、`ingress_failed`（ERROR）、`empty`（EMPTY）、`in_progress`（DEFERRED）のイベント行が0件と再現。**migration 0013はこの3結果経路の安全event_log補完だけ**を行う。UPDATED（`generation_published`）とEXCLUDED（`exclusion_finalized`）は既存の`result_code=SUCCESS`の安全イベントで記録済み。SKIPPEDとその他ERRORも既存の安全イベントを維持する。6 outcomeに対する1行ずつの回帰CIの完了を要する。
- **R3の失敗経路**：全記事HTTP/Code/Postgresノードは失敗出力を接続。サイト単位失敗は`finish_sync_run_guarded(...,'FAILURE',...)`による正常な失敗終端から次サイトへ進み、1320のようなrunの`RUNNING`取り残しを発生させない。
- **R4の運用**：CFG-14は未設定、自動奪取・heartbeat・初期cleanupなし。RUNNING/lockの管理者回収はowner確認付きSQLとevent_log記録を備えたrunbookで取り扱う。
- **検索WF**：WF-SEARCH-01は削除・不要化していない。同期WF突合から独立した**未製造の必須成果物**であり、別の製造・受入検証タスクとして残す。

## 5. PR②への引渡しと受入条件（**PR①マージ後のみ**）

1. **設計判断と実装の峻別**：§2の設計側判断（2026-11-16）を実装。新たな設計判断を追加しない。PH-3/4の復旧はmigration 0012を正とする。DB関数／migrationの変更は、**6 outcomeのevent_logの欠落**または**PH-4回復CI不合格**を確認した場合のみ、範囲を限定した0013に限る。MODEL_SELECTION・Schedule disabled・candidate_limit=1は維持。
2. **ND-SYNC-008記事反復**：Site Loopと別の`Loop Over Items` (batch size 1) を候補単位に構成。Candidate dispatchから各Resultまでを**同一記事**で反復し、全記事完了出力からのみSummarize siteへ接続する。上限1は処理件数の制限であり、Loopの省略条件ではない。
3. **現在のitem参照**：`$('Build candidates').all(0,run)[0]`／`$('Parse article snapshot').all(0,0)`の先頭固定を排除。記事ごと・サイトごと・段階ごとに別itemが混同されないことを検証する。
4. **NULL番兵**：`empty`／`ingress_failed`は`wp_post_id=null`必須。その他は`/^[1-9][0-9]*$/`の文字列必須。fallbackで`Process candidate safely`へ送る。**PR #121はPR②に吸収しクローズ済み**。
5. **SYNC_CONFIG**：`deploy_arbw_n8n.py`の1か所に非機密設定値を定義し、`MODEL_SELECTION`と同じパターンでワークフローへ埋込む。数値の散在・外部runtimeファイルを禁止。設定は§2(a)〜(g)の確定値どおり。
6. **WHND-06結合テスト**：Build candidatesの**実出力からSummarize siteまで**を通し、upsert／complete_deleted／resume_candidate／in_progress／empty／ingress_failedをすべて確認。暫定的に候補上限2以上の試験、2件目参照の正当性、全サイト上限消費、番兵、結果ループ終端を試験し、試験後の設定は1のまま。
7. **R2回復の統合CI（訂正）**：PH-3の既存DB統合テストに加え、TX07失敗→ST-04/PH-4→次回PH-1再取得→チャンク／Embedding→新世代公開までをDB統合CIで検証。**旧公開世代・検索抑止・ownerを保持**。0012で実装済みのため0013を前提にしない。回復用の0013はこのCIで欠陥を確認したときだけ検討。
8. **R3 DB原子性とログ**：`begin_if02_article`のID確定＋排他原子性、仮候補とlock下最終状態の不一致時SKIPPED/ERROR＋無変更、全6 outcomeでevent_log**各1行**をDB統合CIで検証。実測で欠落したERROR（ingress_failed）／EMPTY／DEFERREDのみをmigration 0013で補完（既存のUPDATED／EXCLUDED／SKIPPEDのDB関数は改変しない）。
9. **R3の全失敗経路**：記事ループ内の全HTTP/Code/Postgresノードにエラー出力を接続し、段階別Mark→record_safe_candidate_failureに到達させる。サイト単位（Resolve account〜Finish sync run）の失敗はrunをFAILUREで閉じた上で次サイトへ進める。RUNNINGの取り残し0件をテスト。
10. **LOCK-04**：PH-2解放後の`resume_if02_generation`再取得は原子的。別owner保有時は旧状態・旧公開を変えずSKIPPED／ERROR。既存CIで不足すれば競合テストを追加。
11. **R4の初期除外とrunbook**：CFG-14未設定、自動lock奪取なし、heartbeatなし、旧世代cleanupなし。管理者向けに照会SQL（RUNNING、lock、ST/PH）とowner一致解放・FAILURE終端SQL、event_log記録手順を追記。SQLの実行は作業範囲外。
12. **検索WF残作業**：WF-SEARCH-01は設計必須のまま**未製造**。同期PR②の「逸脱ゼロ」に含めて無理に製造済みとしない。別の製造残タスク・工期上の未完了成果物として明示。
13. **レビュー資料**：§3の126 IDと実装ノード／SQL関数をPR本文で対応付け、§2の設計側判断からの**無断逸脱0件**を示す。CIで未検証の責務は実装済み・動作証明済みと混同しない。

## 6. 確認・承認ゲート

- 本書はdocsのみの設計変更案。**PR①は先にHumanレビュー→マージ**、PR②の製造はその後に開始。
- `migrate`またはオーナー承認済みの1記事時間計測以外のWF実行は突合完了までしない。本番sync、Schedule活性化、無断PRマージは禁止。
- §2で定義していない新規の設計不一致を見つけた場合は実装を止め、設計側判断を待つ。
