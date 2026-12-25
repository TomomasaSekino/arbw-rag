# Luna self-hosted runner setup

## 登録済み構成と適用範囲

ARBWのrunnerはLunaホストOS上に登録・常駐化済みである。通常運用で再登録やサービス再構築は不要。以下の作成・起動手順は構成を再現するときに使用する。Lima VM内部にはrunnerを配置しない。

| 項目 | 確認済みの値 |
| --- | --- |
| 登録先 | `TomomasaSekino/ARBW` Repository-level self-hosted runner |
| 名前 | `luna-arbw-host` |
| directory | `/Users/luna-user/actions-runner-arbw` |
| labels | `self-hosted`, `luna`, `arbw` |
| 確認時version | `2.337.0` |
| サービス | `system/com.github.actions.runner.arbw` |
| 実行ユーザー | `luna-user` |

`/Users/luna-user/actions-runner`の別runnerは既存環境であり、ファイル、登録、プロセス、サービスを絶対に変更しない。本手順の操作対象はARBW専用directoryと上記サービスに限定する。

このrunnerはRepository-levelであり、labelsが同じでも他Repositoryから直接共有利用できない。他RepositoryでもLunaを使用する場合は、別runner directory・別Repository登録が必要である。GitHub Organization-level runnerへ移行した場合に限り、Repositoryアクセス制御を設定して複数Repository共有を検討できる。[GitHubのrunner登録範囲](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/add-runners)

再登録が必要な場合だけ、ARBWの`Settings` → `Actions` → `Runners` → `New self-hosted runner`でLunaのOSとarchitectureに合う配布物と登録手順を取得する。登録名は`luna-arbw-host`、追加labelsは`luna,arbw`とし、defaultの`self-hosted` labelを維持する。registration tokenやrunner credentialをGit、workflow、ログ、`runtime.env`へ保存しない。tokenは登録時だけ使用し、登録コマンドを端末履歴やトランスクリプトへ残さない。

## ヘッドレスLaunchDaemon方式

GitHub標準macOS `svc.sh`のLaunchAgent方式は、LunaのヘッドレスSSH環境でGUI domainを利用できず起動に失敗した。`~/Library/LaunchAgents/actions.runner.TomomasaSekino-ARBW.luna-arbw-host.plist`は構文正常だったが起動できず、この標準LaunchAgentは無効化済みである。再有効化しない。

正式なentry pointは`/Users/luna-user/actions-runner-arbw/runsvc.sh`とする。カスタムサービスでも`runsvc.sh`を使用することが[GitHub公式手順](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/configure-the-application)で指定されている。手動`./run.sh`でもrunner動作は確認済みだが、現在はLaunchDaemonで常駐している。同じ登録の手動runnerとLaunchDaemonを同時起動しない。

### plist作成と権限

以下はLuna上でHumanが行う再構築手順。実行前にActions jobが動いていないことを確認する。`luna-user`が既存Lima環境を使えること、`runsvc.sh`が実行可能であること、`_diag`が同ユーザーから書き込めることを確認する。

```sh
test -x /Users/luna-user/actions-runner-arbw/runsvc.sh
sudo -u luna-user mkdir -p /Users/luna-user/actions-runner-arbw/_diag
sudo -u luna-user test -w /Users/luna-user/actions-runner-arbw/_diag
sudo vi /Library/LaunchDaemons/com.github.actions.runner.arbw.plist
```

上記のplistへ以下を保存する。HOMEとPATHはLaunchDaemonへ明示的に設定し、Secretは記載しない。

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.github.actions.runner.arbw</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/luna-user/actions-runner-arbw/runsvc.sh</string>
  </array>
  <key>UserName</key>
  <string>luna-user</string>
  <key>WorkingDirectory</key>
  <string>/Users/luna-user/actions-runner-arbw</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>/Users/luna-user</string>
    <key>PATH</key>
    <string>/opt/local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/Users/luna-user/actions-runner-arbw/_diag/launchd.stdout.log</string>
  <key>StandardErrorPath</key>
  <string>/Users/luna-user/actions-runner-arbw/_diag/launchd.stderr.log</string>
</dict>
</plist>
```

ownerは`root:wheel`、modeは`0644`にする。runner directory全体への再帰的owner/mode変更は行わない。

```sh
sudo chown root:wheel /Library/LaunchDaemons/com.github.actions.runner.arbw.plist
sudo chmod 0644 /Library/LaunchDaemons/com.github.actions.runner.arbw.plist
plutil -lint /Library/LaunchDaemons/com.github.actions.runner.arbw.plist
ls -l /Library/LaunchDaemons/com.github.actions.runner.arbw.plist
```

### 読み込み・起動

新規読み込み時は次を実行する。登録済みの稼働中サービスへbootstrapを繰り返さない。既存plistを更新した場合だけ、jobがないことを確認して`sudo launchctl bootout system/com.github.actions.runner.arbw`でARBWサービスを解除してから読み込み直す。

```sh
sudo launchctl enable system/com.github.actions.runner.arbw
sudo launchctl bootstrap system /Library/LaunchDaemons/com.github.actions.runner.arbw.plist
sudo launchctl kickstart system/com.github.actions.runner.arbw
```

`RunAtLoad=true`によりbootstrap時にも起動する。エラー時は同じ操作を反復せず、次の状態表示とログを確認する。

### 稼働確認

```sh
sudo launchctl print system/com.github.actions.runner.arbw
```

`state = running`と`pid`を確認し、次の例の`12345`をそのPIDへ置き換える。USERが`luna-user`であることとARBW専用プロセスであることを確認する。

```sh
ps -p 12345 -o user=,pid=,ppid=,etime=,command=
tail -n 50 /Users/luna-user/actions-runner-arbw/_diag/launchd.stdout.log
tail -n 50 /Users/luna-user/actions-runner-arbw/_diag/launchd.stderr.log
```

今回の起動時刻以降のstdoutに`Connected to GitHub`と`Listening for Jobs`が現れ、GitHubのARBW runner画面で`luna-arbw-host`がOnline/Idleとなることを確認する。過去のログ行だけで復帰成功と判断しない。ログはLuna上で確認し、credentialやSecretが含まれていないことを確認せずGitやチャットへ転載しない。

### KeepAlive確認

Actions jobがない状態で、`launchctl print`の現在PIDを記録してから、ARBWサービスだけへSIGTERMを送る。

```sh
sudo launchctl kill SIGTERM system/com.github.actions.runner.arbw
```

launchdの再起動処理を待ち、上記の`launchctl print`・`ps`・ログ確認を再実行する。以前と異なるPID、`Connected to GitHub`、`Listening for Jobs`への復帰を確認する。この確認中はkickstartや手動`run.sh`を実行せず、KeepAliveによる自動復帰を確認する。

実機ではプロセスkill後にPIDが変わり、GitHubへ再接続して`Listening for Jobs`まで自動復帰した。Luna本体の再起動試験は、稼働中のASFNPS VMを停止させるリスクがあるため未実施である。プロセス再起動成功とホスト再起動後の起動確認を混同しない。

## Luna Machine Verificationの正式成功実績

- run: [34004664566](https://github.com/TomomasaSekino/ARBW/actions/runs/34004664566)
- target/main commit: `f251a05b220e75c13a6b1931634ee0c4e3221ea5`
- result: **PASS**
- `EXIT_CODE=0`

この成功は上記commitに対する実績であり、将来のcommitの検証結果を代替しない。以後はActionsの`Luna Machine Verification`へ承認対象の完全な40桁SHAを指定し、結果をHumanが確認・承認する。

今回の証跡はLunaローカルの`~/arbw-verification-evidence/34004664566/`へ退避済みである。

- `environment.json`
- `smoke-path.json`
- verification log
- `SHA256SUMS`

これらのローカルファイル自体は本変更でcommitしない。`runtime.env`、既存run backup、runner credentialもGitへ保存しない。
