# ARBW macOS移行手順（main最新版対応・工程2の実機結果反映、2026-11-15）

対象はlunaの既存共有n8nとARBW専用PostgreSQL 16＋pgvectorクラスタ。既存SHAMAN/ASFNPS、共有n8n設定、旧Lima、旧DBは変更・停止・削除しない。工程2の実機記録はPR #110の成果を引き継ぎ、工程3以降はIssue #113の確定仕様に従いGitHub Actions経由で実施する。このDraft PRの作業は実機・n8n・DBへの操作を含まない。

**必須停止条件**：DBポート5433、PostgreSQL 16.15／pgvector 0.8.0、Embedding次元1024は確定。採用Embeddingモデルとrevisionは比較結果による確定待ちであり、それまでmigrationのActions実行を禁止する。ログ・git・Workflow JSONにパスワードを記録しない。各工程の合格判定前に次へ進めない。

## 1. 読取り専用の事前確認（sudo不要）

作業リポジトリは `~/ARBW`。再確認時は**リモートのmain最新コミット**と作業ツリーのHEADを照合し、固定SHAは使用しない。次のコマンドは参照のみで、sudo・fetch・checkoutを行わない。

~~~sh
cd ~/ARBW
git rev-parse HEAD
git ls-remote origin refs/heads/main
python3 manufacturing/scripts/macos_migration_preflight.py --db-port 5433
dscl . -list /Users UniqueID
dscl . -list /Groups PrimaryGroupID
~~~

レビュアーの判定基準：`git rev-parse HEAD` と `git ls-remote origin refs/heads/main` のSHAが一致し、preflightが result=read_only / changes=0、既存n8n・PostgreSQL・TCP LISTEN（IPv4/IPv6）・LaunchDaemon状態を確認できること。not_reachable / unverified だけで空きポートを断定しない。既存UID/GIDとの重複を確認する。

**工程1の判定記録（2026-11-14、オーナー提示の実機確認結果）**：既存の使用中TCPポートを確認し、ARBW専用ポートは `5433` とした。UID `300`・GID `300` は未使用として選定。既存の `_postgres` ユーザーとそのクラスタには触れず、ARBW専用LaunchDaemonのLabel・plistの重複がないことを確認。MacPorts `selfupdate` は同日実施済み。個々の既存使用ポート番号は本書には転記せず、原出力に基づいて判定したものとする。

**工程1の出力を提示してレビューを依頼する。** 以上の値は工程2の設計値として本書に反映済み。再確認時に競合が見つかれば工程2へ進まず、レビュアーが本書を修正する。

## 2. PostgreSQL 16＋pgvector専用クラスタの新規作成

次の構成はARBW専用の設計値であり、オーナーに技術値の選定を求めない。実機既存パスとの衝突があれば**レビュアーが本書を変更**する。共有n8n・旧Lima・旧DB、既存MacPortsのPostgreSQLクラスタや起動項目には触れない。

~~~sh
ARBW_PG_OS_USER=_arbw_pg
ARBW_PG_GROUP=_arbw_pg
ARBW_DB_NAME=arbw
ARBW_PGDATA=/opt/local/var/db/arbw-pg16/data
ARBW_PG_SOCKET_DIR=/opt/local/var/run/arbw-pg16
ARBW_PG_LOG_DIR=/opt/local/var/log/arbw-pg16
ARBW_PG_LOG=/opt/local/var/log/arbw-pg16/server.log
ARBW_PG_PLIST=/Library/LaunchDaemons/com.arbw.postgresql16.plist
ARBW_PG_LABEL=com.arbw.postgresql16
PG_BIN=/opt/local/lib/postgresql16/bin
PG_CONFIG=/opt/local/lib/postgresql16/bin/pg_config
ARBW_DB_PORT=5433
ARBW_PG_UID=300
ARBW_PG_GID=300
ARBW_PGVECTOR_BUILD_DIR="$HOME/arbw-pgvector-build"
ARBW_PGVECTOR_SOURCE="$ARBW_PGVECTOR_BUILD_DIR/pgvector"
~~~

**停止条件**：専用UID/GID `300`・ポート `5433`・OSユーザー・データディレクトリ・socketディレクトリ・plistが実行時点で既存環境と競合する場合は工程2を中止する。既存の `_postgres` ユーザーや既存クラスタを変更しない。

工程1の確定値に従いコマンドをオーナーが実行する。sudo操作はオーナー担当。MacPortsの `selfupdate` は2026-11-14に実施済みであり再実行しない。**`port upgrade outdated` は実行しない。** PostgreSQL 16は `postgresql16` のみで導入する。`initdb`・`postgres`・`psql` は `postgresql16` に含まれ、`postgresql16-server` はMacPorts標準のLaunchDaemonと `postgres` ユーザーを追加するだけのためARBWでは使用しない。パッケージ既定のクラスタ初期化や `port load` は行わず、ARBW専用クラスタだけを別途作る。pgvector v0.8.0はMacPortsに無いため、公式ソースをホームディレクトリ配下にcloneして導入する。

~~~sh
cd ~/ARBW
port installed postgresql16
# 未導入の場合のみ。selfupdate済み、port upgrade outdated は実行しない。
sudo port install postgresql16
test -x "$PG_CONFIG"
"$PG_CONFIG" --version
test "$("$PG_CONFIG" --bindir)" = "$PG_BIN"
test -x "$PG_BIN/initdb" && test -x "$PG_BIN/postgres" && test -x "$PG_BIN/psql"
# ソースの取得先はホームディレクトリ配下の作業用ディレクトリとする。
mkdir "$ARBW_PGVECTOR_BUILD_DIR"
git clone --depth 1 --branch v0.8.0 https://github.com/pgvector/pgvector.git "$ARBW_PGVECTOR_SOURCE"
cd "$ARBW_PGVECTOR_SOURCE"
make PG_CONFIG=/opt/local/lib/postgresql16/bin/pg_config
# v0.8.0・PG_CONFIG一致を確認後、オーナーが実行
sudo make PG_CONFIG=/opt/local/lib/postgresql16/bin/pg_config install
~~~

専用OSユーザーとグループを登録する。initdbに文字コード・ロケール指定がないと実機ではSQL_ASCIIで初期化され、日本語の`manufacturing/README.md:142`にある「PostgreSQL文字単位」のchunk検証が成立しない。CIの `pgvector/pgvector:pg16` はUTF8。次のUID/GIDはレビュアーが空き番号を照合済みであることが必須。**作成前に**同名ユーザー・グループが無いことを別ブロックで確認する。両方の出力が `eDSRecordNotFound` の場合だけ次の作成ブロックへ進み、どちらかが存在する場合は中止して上書きしない。

~~~sh
dscl . -read /Users/_arbw_pg
dscl . -read /Groups/_arbw_pg
~~~

~~~sh
cd /
sudo dscl . -create /Groups/_arbw_pg
sudo dscl . -create /Groups/_arbw_pg PrimaryGroupID "$ARBW_PG_GID"
sudo dscl . -create /Users/_arbw_pg
sudo dscl . -create /Users/_arbw_pg RealName "ARBW PostgreSQL service"
sudo dscl . -create /Users/_arbw_pg UniqueID "$ARBW_PG_UID"
sudo dscl . -create /Users/_arbw_pg PrimaryGroupID "$ARBW_PG_GID"
sudo dscl . -create /Users/_arbw_pg NFSHomeDirectory /var/empty
sudo dscl . -create /Users/_arbw_pg UserShell /usr/bin/false
id _arbw_pg
test ! -e "$ARBW_PGDATA" && test ! -e "$ARBW_PG_SOCKET_DIR"
sudo install -d -m 700 -o _arbw_pg -g _arbw_pg "$ARBW_PGDATA"
sudo install -d -m 700 -o _arbw_pg -g _arbw_pg "$ARBW_PG_SOCKET_DIR"
sudo install -d -m 700 -o _arbw_pg -g _arbw_pg "$ARBW_PG_LOG_DIR"
locale -a | grep -x en_US.UTF-8
sudo -u _arbw_pg "$PG_BIN/initdb" -D "$ARBW_PGDATA" --encoding=UTF8 --locale=en_US.UTF-8 --auth-local=peer --auth-host=scram-sha-256 -U _arbw_pg
sudo -u _arbw_pg tee -a "$ARBW_PGDATA/postgresql.conf" >/dev/null <<EOF
listen_addresses = '127.0.0.1'
port = $ARBW_DB_PORT
unix_socket_directories = '$ARBW_PG_SOCKET_DIR'
EOF
~~~

専用LaunchDaemonのLabelと実パスは上記の設計値を使う。既存の com.shaman.n8n.plist を編集・流用しない。

~~~sh
cat <<EOF | sudo tee "$ARBW_PG_PLIST" >/dev/null
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$ARBW_PG_LABEL</string>
<key>UserName</key><string>_arbw_pg</string>
<key>GroupName</key><string>_arbw_pg</string>
<key>ProgramArguments</key><array><string>$PG_BIN/postgres</string><string>-D</string><string>$ARBW_PGDATA</string></array>
<key>WorkingDirectory</key><string>$ARBW_PGDATA</string>
<key>RunAtLoad</key><true/>
<key>KeepAlive</key><true/>
<key>StandardOutPath</key><string>$ARBW_PG_LOG</string>
<key>StandardErrorPath</key><string>$ARBW_PG_LOG</string>
</dict></plist>
EOF
sudo chown root:wheel "$ARBW_PG_PLIST"
sudo chmod 644 "$ARBW_PG_PLIST"
plutil -lint "$ARBW_PG_PLIST"
sudo launchctl bootstrap system "$ARBW_PG_PLIST"
"$PG_BIN/pg_isready" -h 127.0.0.1 -p "$ARBW_DB_PORT"
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d postgres -X -Atqc 'SHOW server_version;'
~~~

専用クラスタ管理者でロールとDBを作る。SQLは個別の `psql -X -c` で1文ずつ実行する。**対話入力はパスワード設定の `\password` 2行だけ**とし、複数行SQLを貼り付けない。パスワードはオーナーのみが対話入力し、出力・GitHubに貼らない。

~~~sh
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d postgres -X -c 'CREATE ROLE db_owner NOLOGIN;'
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d postgres -X -c 'CREATE ROLE db_migrator LOGIN;'
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d postgres -X -c 'CREATE ROLE db_sync LOGIN;'
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d postgres -X -c 'CREATE ROLE db_search NOLOGIN;'
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d postgres -X -c 'CREATE ROLE db_monitor NOLOGIN;'
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d postgres -X -c 'CREATE ROLE db_backup NOLOGIN;'
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d postgres -X -c 'GRANT db_owner TO db_migrator;'
# パスワード設定だけ対話接続
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d postgres -X
~~~

~~~sql
\password db_migrator
\password db_sync
\q
~~~

データベース作成は `postgres` DBに接続する。作成後のSQLは `arbw` DBへ接続し、個別の `psql -d arbw -X -c '...'` で実行する。`\connect` は使用しない。

~~~sh
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d postgres -X -c 'CREATE DATABASE arbw OWNER db_owner;'
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d arbw -X -c 'CREATE EXTENSION vector WITH SCHEMA public;'
sudo -u _arbw_pg "$PG_BIN/psql" -h "$ARBW_PG_SOCKET_DIR" -p "$ARBW_DB_PORT" -d arbw -X -c "SELECT extversion FROM pg_extension WHERE extname='vector';"
~~~

レビュアーの判定基準：PostgreSQL 16と採用版pgvectorが有効、専用データ領域0700、TCPは127.0.0.1の採用ポートのみ、専用LaunchDaemon稼働、vector拡張がpublicにある。db_migratorはdb_ownerに切替可能、db_syncはログイン可能で、他環境が不変。

**工程2の実機判定記録（luna、2026-11-15）**：PostgreSQL **16.15**、pgvector **0.8.0**（`public`）、文字コード **UTF8**／ロケール **en_US.UTF-8**。データ領域は `_arbw_pg` 所有・権限 **0700**。TCP LISTENは **127.0.0.1:5433のみ**、専用LaunchDaemon `com.arbw.postgresql16` が稼働。アプリケーション用ロールは **db_migrator** と **db_sync** のみ `LOGIN`、db_migratorは `db_owner` の `MEMBER`、DB `arbw` の所有者は `db_owner`。**工程2合格**。

導入時の記録：lunaで `postgresql16-server` を導入した際、post-activateの `dscl . -delete /Users/postgres NFSHomeDirectory` が `eDSPermissionError` で失敗。MacPortsによって `postgres` ユーザー（UID **503**／GID **502**）と `/Library/LaunchDaemons/org.macports.postgresql16-server.plist`（`Disabled=true`、未ロード）が作成されたが、ARBWには影響しないため**残置**。既存の `_postgres` やARBW専用の `_arbw_pg` を変更しない。

**工程2の実行出力を提示してレビューを依頼する。** 秘密値は貼らない。

## 3. migration 0001〜0012のActions経由適用

1. 対象は専用クラスタ `127.0.0.1:5433` の `arbw` のみ。n8n Credential `ARBW / Postgres Migrator` はオーナーが登録済み（`db_migrator`）。DBパスワードをGitHub Secrets・Actionsログ・Workflow JSON・ファイルへ保存しない。
2. `manufacturing/deploy/deploy_arbw_n8n.py` が、既存の12本のrenderer（Runbook旧工程3と同じ `render_initial_schema.py` から `render_retry_public_list.py`）を正順序で実行し、**1024次元**で SQL を生成。SQLはデプロイ時に `ARBW | Apply migrations` のCodeノードへ埋め込まれ、Webhook入力からSQLを受け取らない。SQL生成でDB接続・SQL適用は行わない。
3. 公式モデル比較の結果をIssue #113に記録し、採用モデル・revisionを承認後、deploy側の `MODEL_SELECTION` 一か所を更新する。**`approved=false` または revision 未確定では `migrate` 実行を拒否**する。
4. オーナーがモデル選定変更をmainへマージし、`deploy-arbw-n8n.yml` の成功を確認する。その後、Actions `run-arbw-n8n.yml` の `workflow=migrate` をmainから起動する（JST 07:00〜07:35、12:00〜12:35、19:00〜19:35は実行禁止）。
5. n8n Workflowはマイグレーション記録 `arbw.schema_migration` により済／未済を判定し、未適用のみ0001〜0012を1件ずつ実行する。0001の適用前は履歴テーブルの存在を確認する。1件でもSQLエラーが出たら停止し、新たな台帳や自動再試行を作らない。
6. `arbw-run-result.json` で適用／スキップされたmigration IDと結果を確認する。モデル条件登録も同じrunの最後で完了し、DB外の秘密値は結果に含めない。

**合格判定**：`arbw.schema_migration` に0001〜0012の12件がそろい、初期schemaの1024次元と採択モデル条件が一致する。出力の証跡なしで完了扱いにしない。Workflow公開とmigration適用を混同しない。

## 4. embedding_conditionの採択モデル登録

`ARBW | Apply migrations` の最終Postgresノードが行うため、別のSQL手入力・sudo操作は不要。採用provider/model/revision/1024次元が確定してからのみ実行する。ACTIVEが無ければ新規登録し、同一設定のACTIVEは無変更、異なるACTIVEがある場合は失敗させる。Credentialは `ARBW / Postgres Migrator`。**比較前に仮のVoyageモデルを正式採用したことにはしない。**

## 5. n8nのPostgres Credential

オーナーが作成済みの次のCredentialを再利用する。deployは `GET /credentials` から**名前で照合するのみ**で、生成・パスワード再設定・PostgreSQLの `ALTER ROLE`・`pg_ident` 更新を行わない。

- `ARBW / Postgres Migrator`：127.0.0.1、5433、arbw、db_migrator（migration専用）
- `ARBW / Postgres`：127.0.0.1、5433、arbw、db_sync（同期専用）

登録はn8nのCredential内。GitHubにはDBパスワードを保存しない。

## 6. Actionsから本番同期Workflowを配備

モデル選定が確定し、所定の変更がオーナーによりmainへマージされたら、`deploy-arbw-n8n.yml` が固定表の `wf_sync_01_public_rest.json`、`wf_embedding_model_comparison_manual.json`、`wf_apply_migrations.json` を配備する。同期用のPostgres Credentialは `ARBW / Postgres`、Embedding APIは採用モデルに対応する既存n8n Credentialを使う。WebhookはHeader Auth、手動起動入口を維持し、同期Scheduleは `disabled:true`。APIキー・パスワードをWorkflow JSONに埋め込まない。

## 7. 最初の1記事をActionsから同期して時間を実測

工程3〜6の合格後、オーナーが `run-arbw-n8n.yml` の `workflow=sync` をmainから1回実行する。初期の候補上限は1件で、既存の候補選定が対象記事を決める。分岐・ループ終了後のWebhook応答は**1件**とし、`processed_count`（処理対象数）、`success_count`（UPDATED／EXCLUDED／UNCHANGED）、`failure_count`（失敗数）、`execution_id`（サイトごとの実行ID配列）を返す。

n8nの保存済み実行データから、公開RESTの一覧・詳細GET、チャンク生成、TX05/06/07、DBの公開確定までのノード時刻・エラーを確認する。別の計測用ノード・DBテーブルは追加しない。Article IDを直接指定する機構や自動全件処理を増やさない。成功証跡が無ければこの工程は不合格。

## 8. Schedule有効化（オーナー承認後）

工程7の処理時間と共有n8nの運転状況を実測して、毎日01:00 JSTでASFNPS投稿帯に干渉しない候補上限を決める。Scheduleの有効化は**別PRとオーナーの明示承認**の後にのみ行う。承認前は `disabled:true` を維持し、定期実行しない。

---

**本書と本Draft PRの変更・マージは、migration適用、実機での本番同期、Schedule有効化そのものを意味しない。**
