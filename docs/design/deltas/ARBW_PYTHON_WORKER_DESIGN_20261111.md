# 旧Python worker設計（2026-11-11）— 2026-11-12のオーナー決定により置き換え

**重要：このファイルの「Python worker」「読取サービス」「個別の秘密ファイル」「n8n受付専用」の構成は廃止。実装指示として使用しない。** 新たな正本はAD-009（`docs/02_architecture_decisions.md`）と`ARBW_MACOS_NATIVE_PLATFORM_DESIGN_20261110.md`の2026-11-12改訂。過去のPR #93がmainへ入った履歴を消さず、再利用できる不変条件だけを本書に残す。

## 旧設計からn8nへ引き継ぐ内容

| 旧#93設計・資産 | 共有n8nで引き継ぐ内容 | 変更点／未確定 |
|---|---|---|
| キューと重複拒否 | 必要ならDB上に残件・再試行時刻を永続化し、同じ記事の再実行を排他・冪等にする | Python workerの`sync_request/sync_job`スキーマと`db_ingress`を必須化しない。先に1記事の時間計測と運用を確定 |
| lease／`owner_token`／`execution_id` | 所有者UUIDとロック、期限、heartbeat、実行終了・再開の安全性を維持 | n8n側がDB関数を呼ぶ。run UUIDとn8nの文字列実行IDを混同しない。期限・heartbeat間隔は実測/設計で確定 |
| TX05〜09（PR #94、migration 0005〜0009） | 既存SQL関数をn8n Postgresノードからパラメータ化呼出 | 名前・引数はそのまま。Postgres接続はn8n Credentialを使う |
| TX10／TX11／TX12・ST/PH状態 | 元状態保持、成功時の世代原子切替、失敗段階確定、ロックのowner一致解放、旧公開世代の保持 | 0010〜0014はそのまま移さず後継設計。**D3は未修正** |
| WordPressスナップショット | BR-09の公開`post`・`publish`のみを無認証HTTPS GET。初回全件／通常増分／削除の全ページ照合とサイト帰属を維持 | 秘密情報のない固定サイト一覧と共通HTTP Requestノード1つを使う。URLはサイト一覧のbase URLに`/wp-json/wp/v2/posts`を足して組み立てる。HTTP Requestは`authentication: none`、`method: GET`。WordPress Credentialや秘密ファイルは使わない |
| チャンク分割とEmbedding検証 | PR #85のn8n Code JS・テストケースを再利用候補とする。Unicode geometry、件数・有限値・モデル識別・次元一致を維持 | **Codeノードで`$env`／`require`は禁止**。依存ライブラリなしのJSでチャンク化し、Ollamaまたは外部APIをHTTP Requestノードで呼ぶ。既存チャンクからEmbeddingだけ再生成できる設計とする |
| ERR-01〜11・未知段階fail closed | フェーズ別エラー、所有者不一致・不明段階の停止と機密値非ログを継承 | 旧ノード番号とERRの対応は参照資料。未割当ERRを推測して埋めない |
| サイト境界 | `(account_id,wp_post_id)`、元サイト・公開世代・検索の分離を維持 | 非秘密サイト一覧の`siteId`と`account_id`を固定対応し、無認証GETの共通ノードで取得。#88はサイト一覧登録だけで追加できる方式に合わせて後続改訂 |
| 性能/計測 | WordPress GET・チャンク・Embedding・DBの工程別所要時間を**最初はn8nの実行データで計測**する | 01:00 JSTの日次実行が07:30の禁止帯より前に確実に終わる記事数上限を実測から決定。初回全件はオーナー指定時刻に手動実行し、記事ごとの時刻チェックや途中打切りは作らない。継続記録が必要なら後で計測テーブルを検討 |

## D3：未解消のTX11後継障害

0001〜0009だけのDBでは、以前の実行が`ST-02`で残した記事に対し、現在の正当な所有者が`finish_if02_article(...,'failed')`を実行すると`ARBW_SAFE_FAILURE_STATE_NOT_OWNED`となり、失敗確定・article lock解放ができない。**既知不具合であり解決済みと書かない。**

- 修正は後継TX11 migrationで行い、所有者の失敗記録とTX12の正しいロック解放を区別する。旧0001〜0009の関数名・引数名は勝手に改名しない。
- PR #94の`test_current_owner_can_fail_inherited_st02_after_tx11_successor`（strict xfail）をPASSにする。同時に`test_owned_if02_st02_from_different_execution_is_not_stolen`を維持する。
- **この修正がDB統合テストで成功するまでは、n8nでのARBW本番同期を許可しない**。旧workerでの本番起動禁止を、現在のn8n同期本番禁止へ置き換えた。

## 新方式に引き継がないもの

外部Python workerパッケージ、worker用LaunchDaemon、専用REST読取サービス、ARBW専用秘密ファイル、n8nを10秒以内の受付だけに制限する前提、`db_ingress`受付関数を必須とする経路、worker単独の同時実行数/lease TTL 300秒・heartbeat30秒/再試行最大2回という**未実測の数値**は採用しない。これらの値をn8nの設定へ無断移植しない。

実装順序は、PR #85のn8n資産再棚卸し → **公開記事だけを無認証で取得する共通GETノード1つ＋固定サイト一覧**の設計 → 0015サイト分離・TX11後継D3修正 → Postgresノードで0005〜0009呼出 → **n8n実行データで手動1記事の工程別計測** → 01:00開始で07:30前に確実に終わる記事数上限を決定 → 初回全件は別手動実行 → 承認後に01:00 JSTの日次増分同期を活性化。外部Python worker、WordPress Credential・秘密ファイルは使わない。正式XLSXの全面改訂は別工程。
