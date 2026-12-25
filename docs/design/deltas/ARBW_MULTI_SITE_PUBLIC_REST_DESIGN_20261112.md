# ARBW マルチサイト公開REST取得設計（2026-11-12）

適用方針：mainのAD-009、`ARBW_MACOS_NATIVE_PLATFORM_DESIGN_20261110.md`および`PR85_REUSE_INVENTORY_20261110.md` E節に準拠。初期対象はBR-09の公開済み通常投稿（`post`／`publish`）とする。

## 固定サイト一覧と取得ノード

サイト一覧は**共有n8nのワークフロー内の固定設定**に置き、1サイトにつき`siteId`と`base URL`だけを保持する。認証情報は含めない。サイト追加はこの一覧への1行追加のみとし、サイト別のHTTP Requestノード、WordPress Credential、DBスキーマを追加しない。`account_id`は同期の最初にDBの`arbw.account`で`siteId`から決める（未登録なら登録し、登録済みならそのIDを使う）。

全サイトで共通の**HTTP Request取得ノード1つ**を使う。URLは一覧の`base URL`に`/wp-json/wp/v2/posts`を連結して組み立てる。設定は`authentication: none`、`method: GET`（HTTPS）。当面の対象は`site-a.example`と`site-b.example`の2サイト。

## 公開記事一覧の完全性

毎回、サイトごとに`status=publish`、`per_page=100`、`_fields=id,modified_gmt`で公開記事一覧を全ページ取得する。**全ページ取得の成功**および**取得件数と当該サイトの`X-WP-Total`の一致**を満たした場合に限り「完全な一覧」とする。

## 増分と削除・非公開化

一覧が**完全な場合のみ**、DBの記事ごとの`modified_gmt`と照合する。DBにない新規記事、または`modified_gmt`が変わった記事は本文を取得して取り込む。DBにあって完全な一覧にない記事は検索対象から外す。それ以外の記事は何もしない。

一覧が**不完全な場合は取り込みも除外も行わず**、そのサイトの失敗として記録する。ほかのサイトの同期は継続する。

再取り込み時は本文・チャンク・Embedding・索引の準備完了後にのみ新世代へ切り替え、失敗時は旧世代を維持する。

## サイト識別とDDL境界

同期開始時に`arbw.account`の`siteId`に対応するレコードを参照し、未登録なら登録して`account_id`を取得し、登録済みなら既存の`account_id`を使用する。記事を`(account_id, wp_post_id)`の組で識別し、異なるサイトの同一`wp_post_id`を混同しない。**0015で一本化するDDLの要点**は、`arbw.account`、記事および関連データの`account_id`、`(account_id, wp_post_id)`の一意制約。**migration本体は別PR**で実装する。

## 受け入れ条件

サイトごとに**DBへ登録された公開記事件数が、そのサイトの`X-WP-Total`と一致**すること。2026-11-12に確認した値は`site-a.example`が**70件**、`site-b.example`が**198件**、合計**268件**（当時の実測値）である。
