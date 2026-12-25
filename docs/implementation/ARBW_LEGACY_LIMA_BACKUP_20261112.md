# 旧Lima DBの記録確認と任意退避（2026-11-12）

対象：luna上の旧ARBW用Lima VM `n8n` 内の `arbw-db`。新環境へのデータ移行手順ではありません。

## 今回確定した方針
- **新DBはlunaのmacOSネイティブPostgreSQL＋pgvectorに新規構築する。Docker／Limaには構築しない**（AD-009）。
- 記事の正本はWordPress（AD-004）。既存の公開通常投稿（BR-09）は**無認証HTTPS REST GET**で新DBへ取得する。旧記事・状態レコードをそのまま移行しない。
- ARBWはWordPress Credential・秘密ファイルを使わず、共有n8nの共通HTTP Requestノード1つから公開記事を取得する。旧n8nのcredential、暗号鍵、未稼働ワークフローの公開版を新環境へ移植する必要はない。
- 旧DBの完全復元、旧n8nの全workflow/credentialの復元は**新環境の起動条件ではない**。旧Limaは別途オーナー判断まで停止・削除しない。

## 既に実機で確認済みの記録
2026-10-23にオーナーが取得した結果（`ARBW_handover_2026-10-23.md`）。**旧DBの`article`表の行数581（Draft #85が候補として登録したもの。580件はエラー）。**WordPressの公開記事数ではない**。2026-11-12時点の公開記事数は`site-a.example`が70件、`site-b.example`が198件、**合計268件**（各サイトの`X-WP-Total`）。**

| 対象 | 2026-10-23の値 |
|---|---:|
| 旧DBの`article`表行数（公開記事数ではない） | 581 |
| ST-01 | 580 |
| ST-06 | 1 |
| generation / generation_work / chunk / article_lock | 各0 |
| 実行中run / db_syncセッション | 各0 |
| TX-08・TX-09の成功イベント | 各1 |

上記は**2026-10-23時点の履歴**であって現在のDBの実測値ではない。WordPress由来の記事管理情報と実行履歴は存在したが、記事の世代・本文作業データ・chunkの完成データは0件だった。新DBを旧DBから復元する必要性はこの記録から認められない。

## 現状確認（必要な場合のみ実行）
旧VMを残したまま現在のmigrationや件数を照合する場合、対象PRのレビュー後、`luna-user`で次を実行する。必須の移行作業ではない。

1. `manufacturing/scripts/backup_legacy_lima.sh` をlunaに配置する。
2. `bash backup_legacy_lima.sh` を実行する（**デフォルトは棚卸しのみ**）。
3. 記録は `~/arbw-legacy-backup/<UTC時刻>/` に0700のディレクトリ・0600のファイルとして保存される。結果は `ARBW_BACKUP_DONE mode=inventory` で終わる。**機密値や詳細ログをチャットやPRへ貼らない**。

スクリプトは、停止中のVM/コンテナを起動せず、PostgreSQLの読み取り専用トランザクションでDB一覧・バージョン・拡張機能・`arbw.schema_migration`・各テーブル件数を記録する。記事本文やWordPressのcredentialは取得しない。旧n8nの実行・workflow・credential exportは行わない。

VM名が `n8n`、DBコンテナ名が `arbw-db`、`limactl` の実行パスが `/opt/local/bin/limactl`、VM内でdockerがsudo無しで使えることは環境依存のため、合わなければ停止し実機情報で改訂する。

## 任意のDB退避
旧DBの監査証跡を別途保全する必要が生じた場合に限り、`bash backup_legacy_lima.sh --archive` を実行する。上記の棚卸しに加えて、各DBの `pg_dump -Fc` とパスワードを除いた `pg_dumpall --globals-only --no-role-passwords` を保存する。**旧DBダンプは新DB移行に使わない**。復元が必要になった場合の隔離環境での検証と承認は、その目的が明確になってから別途行う。

`arbw-poc` VMのコピーや旧n8nの認証情報・暗号鍵の移出は本手順の対象外。旧VMを完全復元できるバックアップではない。旧環境の停止・削除は別途承認事項。

## 新DBへの移行手順
新しいmacOSネイティブPostgreSQLに承認済みmigrationを適用し、共有n8nの無認証HTTP RequestノードからWordPress公開記事を取得する。DBのロール・migration・Embedding・RAG検索の検証は新DBを対象とする。SHAMAN/ASFNPSの共有n8nや旧Limaの設定は変更しない。

## 確認状況
PR #98はスクリプトと静的テストの改訂であり、luna実機の実行、旧DBの現状再計測、DB復元は**未実施**。
