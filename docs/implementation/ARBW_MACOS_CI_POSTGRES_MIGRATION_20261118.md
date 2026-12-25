# ARBW macOS CI PostgreSQL 移行手順（段階導入）

> **切替済み（本PR）：ARBWのPR CI 2ジョブを専用macOS Runner `luna-arbw-ci-macos` に移行。** 一時PostgreSQL 16＋pgvectorの結合テストは`manufacturing/ci/run_disposable_pg_macos.sh`で起動・破棄する。
>
> **廃止済みスクリプト：`manufacturing/ci/setup_macos_ci_runner.sh`は本PRでリポジトリから削除。** SSH経由の`dscl`書込み不可、実機の`NFSHomeDirectory`未設定などにより、現在の専用Runner構成に合わないため再実行しない。
>
> **廃止済み（2026-11-18）：** macOS `ci.yml` が3回連続green（PR #146 run 44283365049、dispatch run 44291450571 / 44292002419）となったことを確認後、Lima VM `arbw-ci` を削除し、GitHub Runner `luna-arbw-ci` の登録を解除した。切戻しはrevertのみではできず、[`ARBW_CI_LIMA_MIGRATION.md`](ARBW_CI_LIMA_MIGRATION.md)に従いVMとRunnerを再構築する。

## 現状と目的

- PR CI: macOS専用Runner `luna-arbw-ci-macos` に移行済み。従来のLima `arbw-ci`（Linux）とRunner `luna-arbw-ci` は2026-11-18に廃止済み。
- 本番: luna macOS PostgreSQL 16 + pgvector（OSユーザー `_arbw_pg`、ポート5433、ソケット `/opt/local/var/run/arbw-pg16`）。**CIからアクセスしない**。
- 現行CI: macOSの専用・非特権Runner `luna-arbw-ci-macos`、ラベル `arbw-ci-macos`、一時クラスタ PostgreSQL 16 + pgvector。PostgreSQLはCI実行中だけ起動し、終了時に破棄する。

## 分離条件（必須）

1. **配備Runner `luna-arbw-host` をCIに使わない。** `luna-user` でも `_arbw_pg` でもない専用OSユーザーを作る。sudo・Docker・本番DBの権限・n8n/APIキーを与えない。
2. 専用CIユーザーに `/opt/local/lib/postgresql16/bin/{initdb,pg_ctl,psql,createdb}` とPG16用pgvector拡張を利用可能にする。pgvectorのバージョンを本番と照合する。
3. CIランナー登録は `TomomasaSekino/ARBW` のRepository Runnerとして行い、`luna-arbw-ci-macos` とラベル `arbw-ci-macos` に固定する。登録トークン・認証情報を文書やPRに保存しない。
4. 実行スクリプト `manufacturing/ci/run_disposable_pg_macos.sh` が `RUNNER_TEMP` 内に権限0700の一時データ・ソケットを作成する。外部TCPは無効、ポート55433。**本番ポート5433、ソケット、本番データディレクトリに触れない**。
5. PostgreSQLのテスト用fixtureは権限・スキーマ・ロールを変更し、テスト終了後スキーマを削除する。このため、CI用クラスタ以外では**絶対に実行しない**。
6. 同じホスト上の他Runnerが権限を持つユーザーに共有ワークスペースや秘密情報を渡さない。永続セルフホストCIへの未信頼PRコード投入は別途評価する。PR CIは同一リポジトリからのPRのみを許可し、forkからのPRは最初の検証ステップで拒否する。

## 2026-11-18 実機構築記録

### 発生事象と対応

- luna（macOS 12）にSSH接続し、`sudo bash manufacturing/ci/setup_macos_ci_runner.sh`を実行したところ、ユーザー作成・変更の`dscl`が`eDSPermissionError (-14120)`で失敗した。SSHセッションにフルディスクアクセスがなく、TCC制約で`dscl`/`sysadminctl`のユーザーレコード作成・削除・属性変更が拒否された。
- 部分作成された`_arbw_ci`をCI専用OSユーザーとして使用中。記録された属性は`UniqueID=650`、`PrimaryGroupID=650`、`GeneratedUID`のみ。`NFSHomeDirectory`、`UserShell`、`AuthenticationAuthority`は未設定で、パスワードによるログインはできない。
- グループ`_arbw_ci`（GID 650）は名前解決不可。`chown _arbw_ci:_arbw_ci`は`illegal group name`となるため、所有権操作は数値`650:650`を使う。
- 現在削除済みのセットアップスクリプトは再使用せず、SSH上で手作業により`/Users/_arbw_ci`（権限0700、所有者650:650）を作成した。
- GitHub Actions Runner **2.338.2**（macOS x64）をSHA256照合後に`/Users/_arbw_ci/actions-runner`へ展開した。登録トークンはオーナーの`gh api`で取得し、`config.sh`でリポジトリ専用Runner`luna-arbw-ci-macos`（ラベル`arbw-ci-macos`）として登録した。トークンや秘密情報は本書に記録しない。
- `/Library/LaunchDaemons/com.arbw.ci-runner.plist`を`launchctl bootstrap`し、`UserName=_arbw_ci`で稼働させた。`GroupName`は指定していない。ログは`/var/log/arbw-ci`に出力する。
- 初回dispatch **run 44240405290** は`actions/setup-python`がmacOS上でsudo権限を要求し、sudo不可の`_arbw_ci`では失敗。本PRで`/opt/local/bin/python3.13`の`venv`を`RUNNER_TEMP`に作成する方式へ変更した。以降の依存関係インストール、pytest、skip=0検証は変更しない。

### 現在のRunner構成

| 項目 | 実機値 |
| --- | --- |
| リポジトリ | `TomomasaSekino/ARBW` |
| Runner名 | `luna-arbw-ci-macos` |
| ラベル | `arbw-ci-macos`（加えて`self-hosted`、`macOS`、`X64`） |
| 専用OSユーザー | `_arbw_ci` |
| UID / GID | `650 / 650` |
| ホームディレクトリ（実体） | `/Users/_arbw_ci`（0700、650:650） |
| Runnerディレクトリ | `/Users/_arbw_ci/actions-runner` |
| launchdサービス | `com.arbw.ci-runner` |
| plist | `/Library/LaunchDaemons/com.arbw.ci-runner.plist` |
| ログディレクトリ | `/var/log/arbw-ci` |
| Python | `/opt/local/bin/python3.13`（CI実行時に独立venvを作成） |

### 切替後の運用とロールバック

1. **macOS Runner `luna-arbw-ci-macos` のCI 2ジョブが本PRで成功したことを確認してからマージする。** ジョブログの実行Runner名も確認する。既存トリガー、concurrency、15分のtimeout、docs除外設定は維持する。
2. `_arbw_ci`にはsudoを付与しない。Pythonは`/opt/local/bin/python3.13`から`RUNNER_TEMP`内にvenvを作成し、`actions/setup-python`は使用しない。
3. `setup_macos_ci_runner.sh`は本PRで削除済み。復旧・再登録のためにGit履歴から取り出して実行しない。ホスト設定はSSHから可能な手順だけを用い、`dscl`/`sysadminctl`書込みやGUIを前提にしない。
4. 一時候補`macos-postgres-ci-candidate.yml`は本PRで削除済み。今後は`.github/workflows/ci.yml`を使用する。
5. **切戻しにはLima VMとLinux Runnerの再構築が必要。** 2026-11-18に旧Lima `arbw-ci` VMを削除し、GitHub Runner `luna-arbw-ci` の登録を解除済み。再構築手順は[`ARBW_CI_LIMA_MIGRATION.md`](ARBW_CI_LIMA_MIGRATION.md)を参照する。
6. 本番PostgreSQLのポート5433、クラスタ、n8n、配備Runnerには触れない。

### CI切替のロールバック

- 切戻す場合は[`ARBW_CI_LIMA_MIGRATION.md`](ARBW_CI_LIMA_MIGRATION.md)に従い旧Lima VMとLinux Runnerを再構築した上で、`.github/workflows/ci.yml`のLinux Runner指定とDocker Postgresサービスを復元する。revertだけでは切戻しできない。
- 旧Linux VM `arbw-ci` は2026-11-18に削除済み。GitHub Runner `luna-arbw-ci` の登録も解除済み。
- 本番DBとn8nの復旧・変更作業は不要。専用macOS Runnerそのものの撤去手順は上記「ロールバック（Runnerの撤去）」を参照する。
