# Luna Machine Verification

## 目的

Luna／Lima実機検証は、GitHub Actionsの`Luna Machine Verification` workflowから実行する。Humanは毎回Tera Termでフル検証コマンドを入力せず、対象commitを確認してworkflowをdispatchし、結果を確認・承認する。本ファイル名はPR #9で使用した手順への参照を維持するため変更しない。

## 前提条件

- LunaホストOS上にRepository用self-hosted runnerが登録され、`self-hosted`、`luna`、`arbw` labelsを持つ
- runnerはLima VM内部へ配置しない
- runnerの実行ユーザーが`/opt/local/bin/limactl`とGitHub Actions workspaceを使用できる
- LunaホストのPATH上にPython 3.11以上3.15未満の`python3`があり、正常実行できる。Lunaホストのpipは不要である
- `/opt/local/bin/limactl`はLima v2.2.0である
- `aixiac=Stopped`、ASFNPS用`poc=Running`、`arbw-poc=Stopped`で開始する
- `arbw-poc`内の`/opt/arbw-poc/runtime.env`、`/opt/arbw-poc/run/`、`/var/lib/arbw-poc/model-cache`が存在する
- runner登録手順は`docs/poc/Luna_Self_Hosted_Runner_Setup.md`に従う

開始条件を満たさない場合はfail-fastで停止する。cleanupが操作するのはARBW専用サービスと`arbw-poc`だけであり、`aixiac`およびASFNPS用`poc`を起動・停止・変更しない。

## Humanが実行する操作

1. GitHubのActions画面で`Luna Machine Verification`を開く。
2. `Run workflow`を選び、検証対象の完全な40桁commit SHAを`target_commit`へ入力する。
3. workflow完了後、表示された`TARGET_COMMIT`、8フェーズの結果、cleanup、最終VM状態を確認する。
4. 成功結果と対象commitの一致を確認してから承認する。

workflowは入力SHAをcheckoutし、checkoutしたHEADとの完全一致を確認してから`poc/scripts/luna_machine_verify.sh`を呼び出す。このwrapperはPR #9で確立した`human_verify.sh`の検証・cleanup・証跡ロジックをmachine modeで再利用する。

## 自動検証する内容

1. LunaホストPython、Git head、対象commit、開始時VM状態、ASFNPS用`poc` baselineの確認
2. 対象commitだけを含む配布物とmanifestの生成
3. `arbw-poc`起動、既存runログのLunaローカル退避、runtime資産保護、source配置、runtime preflight
4. dedicated venv再作成、lock導入・完全比較、`pip check`、DB構成、全単体テスト、source機密検査
5. Lima実値、ASFNPS用`poc`無変更、`arbw-poc`の2 vCPU／4 GiB／40 GiB、Lunaホスト情報の確認
6. ARBW／Embeddingサービス起動とsynthetic smoke
7. `environment.json`／`smoke-path.json`の検証・回収、Repository機密検査、`git diff --check`
8. ARBW専用サービス停止、`arbw-poc`停止、最終VM状態とASFNPS用`poc`無変更の確認

途中失敗や割込みでもtrapでcleanupする。既存のmanual entry pointは回帰互換のため残すが、通常運用ではHumanから直接実行しない。

## ログと証跡

stdout／stderrとstep結果はGitHub Actionsのrun logへ保存される。同時にorchestratorはLunaローカルへ次の作業ログを保存する。

```text
/tmp/arbw-luna-machine-verification-<UTC日時>-<PID>.log
```

Secret、認証情報、DB password、DSN、記事本文、全文Query、Embeddingベクトルをログへ出力しない。`runtime.env`を変更せず、GitHubへ送信しない。`existing_run_backup`を含む既存runログ退避物はLunaローカルだけに保持し、Actions artifactやGit Repositoryへ追加しない。

Git管理する機械生成証跡は従来どおり次の2ファイルだけであり、workflowは自動commitしない。

- `docs/poc/evidence/environment.json`
- `docs/poc/evidence/smoke-path.json`

## 結果確認

成功時はActions logに次を表示する。

```text
LUNA MACHINE VERIFICATION: PASS
TARGET_COMMIT=<sha>
environment.json=<path>
smoke-path.json=<path>
log=<Luna local path>
```

失敗時は同じコマンドを反復せず、Actions run URL、対象commitと次の出力を確認する。

```text
LUNA MACHINE VERIFICATION: FAIL
PHASE=<phase>
COMMAND=<safe command identifier>
LOG=<Luna local path>
EXIT_CODE=<code>
```

`CLEANUP=FAIL`が表示された場合は最終VM状態も確認する。Actions logを共有する場合も、機密値が含まれていないことを先に確認する。
