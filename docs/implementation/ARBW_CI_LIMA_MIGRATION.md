# ARBWの通常CIをlunaのLimaへ移す

> **2026-11-18 廃止。** Lima VM `arbw-ci` は削除済み、GitHub Runner `luna-arbw-ci` は登録解除済み。現行CIはmacOS Runner `luna-arbw-ci-macos`。現在の構成は[`ARBW_MACOS_CI_POSTGRES_MIGRATION_20261118.md`](ARBW_MACOS_CI_POSTGRES_MIGRATION_20261118.md)を参照。本書は旧Lima環境を再構築する場合の履歴・手順として保持する。

更新日: 2026-11-11（作成 2026-11-01）

## 対象

- ARBWの`.github/workflows/ci.yml`にある通常CIの2ジョブだけを、GitHub-hosted `ubuntu-latest` からLimaの専用Linux runnerへ移す。
- `manufacturing-postgres-contract` はGitHub Actionsの `services.postgres` を使うため、専用VM内のDocker EngineでPostgreSQL 16 + pgvectorを起動する。
- 他の実機検証Workflowは `runs-on: [self-hosted, luna, arbw]` のまま変更しない。これらのジョブはmacOSで`limactl`を呼ぶため、LinuxのVM内へ移動する対象ではない。
- SHAMANのCI専用VM `shaman-ci`・そのrunnerには一切変更しない。
- ARBWの`arbw-poc` VMと本番n8n/WordPressは変更しない。

## 構成

- VM名: `arbw-ci`（Lima QEMU、Linux x86_64、2CPU、2GiB RAM、25GiB disk）
- GitHub runner名: `luna-arbw-ci`
- 登録先: `TomomasaSekino/ARBW` のリポジトリ専用runner
- GitHub runner labels: `self-hosted`, `Linux`, `X64`, `arbw-ci`
- Guest runnerユーザー: `arbwci`、sudo権限なし
- CI VM内のみDocker有効。DockerグループはVM内管理者相当のためホスト共有・本番Credentialを置かない。
- systemd: `arbw-ci-runner.service`（VMの起動中は自動再接続）
- UbuntuゲストのDockerとPHP CLI（apt）、GitHub Actions `actions/setup-python` のPython 3.13、`actions/setup-node` のNode.js 22を利用。ubuntu-latestに最初から入っているツールは、VMには入っていない前提で扱う。
- VM起動・停止は、既存の`shaman-ci`や`arbw-poc`を操作せず個別管理する。

## 初回構築（lunaのmacOSで実施）

`gh`認証済みであることを確認し、まず移行PRのスクリプトを取得する。

```bash
gh api 'repos/TomomasaSekino/ARBW/contents/poc/scripts/register_arbw_ci_runner.sh?ref=main' --jq '.content' | base64 -D > /tmp/register_arbw_ci_runner.sh
bash -n /tmp/register_arbw_ci_runner.sh
bash /tmp/register_arbw_ci_runner.sh            # mainのguestスクリプトを使う
# マージ前に検証する場合だけ、ブランチ名を引数で渡す
# bash /tmp/register_arbw_ci_runner.sh feat/arbw-ci-on-lima-20261101
```

- ARBWのGitHub runner一覧に `luna-arbw-ci` が `online` と表示されることを確認する。
- 最初のCIは、runner登録まで `Queued` のまま待機する。GitHub-hosted runnerへの自動フォールバックは設定しない。
- エラー時に`shaman-ci`や`arbw-poc`を停止・再構築してはいけない。

## 動作確認

1. PRの`CI`から`repository-verification`・`manufacturing-postgres-contract`が`luna-arbw-ci` runnerで実行されること。
2. Python 3.13で依存関係のロック検証とpytestが成功すること。
3. PostgreSQL/pgvectorサービスを起動した統合テストが成功すること。
4. `systemctl status arbw-ci-runner.service` でguest上の常駐を確認すること。
5. **両CIが成功するまではマージしない。** mainへのマージ・実機Workflow起動はユーザーが判断する。

## 2026-11-11 時点の状態
- runner `luna-arbw-ci`（labels: `self-hosted`, `Linux`, `X64`, `arbw-ci`）は、GitHub上で**登録済み・online**と表示されている（2026-11-10 にAPIで確認）。ただし、まだ一度もジョブを実行していない。
- runnerが本書の手順（`arbwci` ユーザー、`/etc/arbw-ci-isolated`、ホスト共有なし、VM内Docker）で作られたかどうかは、最初のCIの「Verify isolated ARBW CI Lima runner」ステップで確認する。失敗した場合は、runner・VMを本書の手順で作り直すかどうかをオーナーが判断する。
- 本PRで `poc/tests/test_workflows.py` の `runs-on` の期待値を、`ubuntu-latest` からLima runnerのラベルに変更した。

## 2026-11-11 初回実行の結果と対応
- 初回のCI（run 42934812985）は両ジョブとも、隔離確認・PostgreSQLサービスの起動までは成功した。テストは、VMに `node` と `php` が無いため約170件失敗した。
- 対応：`ci.yml` に `actions/setup-node`（Node.js 22）を追加し、`install_arbw_ci_guest.sh` のaptに `php-cli` を追加した。既存VMには、lunaで次を実行してPHPを入れる（`prepare` は再実行しても既存のrunner登録を壊さない）。
```bash
gh api 'repos/TomomasaSekino/ARBW/contents/poc/scripts/install_arbw_ci_guest.sh?ref=feat/arbw-ci-on-lima-20261101' --jq '.content' | base64 -D |
  limactl shell arbw-ci sh -c 'set -eu; umask 077; cat > "$HOME/arbw-ci-guest-install.sh"; chmod 0700 "$HOME/arbw-ci-guest-install.sh"'
limactl shell arbw-ci bash -c 'bash "$HOME/arbw-ci-guest-install.sh" prepare' </dev/null
limactl shell arbw-ci php --version
```

## マージ前の検証（GitHubの利用時間は消費しない）
PRのブランチで、通常CIを手動実行する。ジョブはluna上の `luna-arbw-ci` で動く。
```bash
gh workflow run CI --repo TomomasaSekino/ARBW --ref feat/arbw-ci-on-lima-20261101
gh run list --repo TomomasaSekino/ARBW --workflow CI --branch feat/arbw-ci-on-lima-20261101 --limit 1
```
- 両ジョブが `luna-arbw-ci` で成功したことを確認してからマージする。
- 実行中に、lunaの本番（SHAMAN／ARBWのn8n、DB）の応答が遅くならないかを確認する。遅くなる場合は、VMのCPU・メモリの割当てを見直す。

## GitHub-hostedへ一時的に戻す方法
VMが動かない状態でCIを通す必要があるときは、`ci.yml` の両ジョブの `runs-on` を `ubuntu-latest` に戻し、隔離確認と `docker info` のステップを外したPRを作る。自動では切り替えない（意図しない利用時間の消費を防ぐため）。

## 現状・制約

- GitHub側の変更（CI定義・runner登録スクリプト）はPRでレビューする。
- このリポジトリからlunaを直接操作する手段はない。lunaでの作業はオーナーが行う。
- ホスト側のLima VM総メモリを超えないよう同時稼働数を管理する。VM内でDockerを利用するため、CI処理はmacOSではなくVM内に閉じる。
- GitHub Actionsの通常CIはPRと明示的`workflow_dispatch`のみで、WordPressや本番DBに接続しない。
