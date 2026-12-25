# ARBW：GitHub Actions から共有 n8n を実行する（現行運用 2026-11-17、#154 の統合版に更新）

## 実行経路

ARBW の実行経路は次の3つ。対象はリポジトリの `main` に取り込まれた実装であり、PR の未マージコードを実行しない。

| 経路 | 起動条件 | 実行対象 | 結果の確認 |
| --- | --- | --- | --- |
| **手動 Actions** | リポジトリオーナーが **Actions → ARBW \| n8n Workflow手動実行**（`.github/workflows/run-arbw-n8n.yml`）で `main` を指定して起動 | `sync`、`migrate`、`search-check` | Actions 実行結果と Artifact `arbw-run-result`（`arbw-run-result.json`） |
| **Issue／PR コメント** | オーナーが Issue または PR に `/arbw-run sync` または `/arbw-run search-check 釣りのコツ` とコメント | `sync`、`search-check` のみ。**migrateは不可** | 受付時に👀リアクション。完了後、同じ Issue／PR に結果1件（Actions URL・マスク済みJSON） |
| **deploy one-shot** | オーナーが承認済みの特定PRを `main` へマージしたときに限る、`.github/workflows/deploy-arbw-n8n.yml` 内の限定処理 | PR #128 のマージ時の `migrate` → `sync`（過去の限定修復経路）、PR #148・#149・#161 のマージ時の `migrate` だけ。一般のマージでは実行しない | deploy Actions と修復専用 Artifact |

`embedding-eval`（5モデル比較）は **N1／PR #137 で廃止済み**。手動入力・コメント・配備の対象に含めない。deployの通常の責務は、対象Workflow定義の配備・公開であり、一般のPRマージ時に`sync`や`migrate`を自動実行することではない。

## 実行対象と認証

- **sync**：共有n8nの `ARBW`（統合版）を、認証付きWebhook `/webhook/arbw-sync` から起動する。
- **migrate**：**手動Actionsのみ**。n8nの `ARBW` を認証付きWebhook `/webhook/arbw-migrate` から起動する。過去のPR #128専用one-shotは、例外的な一度限りの実施経路であり、通常運用には使わない。
- **search-check**：`run_arbw_workflow.py` が **runnerから直接** `http://127.0.0.1:5678/webhook/v1/knowledge/search` へPOSTする（K1）。実行前に既存のn8n Header Auth Credential `ARBW / Search Caller` のトークンを生成・ローテーションする。検索語は必須で、資格情報・トークンをコマンド、コメント、結果へ記載しない。

Actionsの実行環境は専用の `luna-arbw-host`（`self-hosted, macOS, X64, luna, arbw`）で、rootでは実行しない。Pythonは `/opt/local/bin/python3.13`、共有n8nは `127.0.0.1:5678`。既存の `N8N_ARBW_API_KEY` と **登録済み**の `ARBW_RUN_WEBHOOK_TOKEN` を使う。**オーナーによる追加Secret登録作業はない**。認証値はGitHubや文書・ログに転記しない。

コメント起動は `issue_comment: created` を使用し、`author_association=OWNER` かつ投稿者loginがrepository_ownerのときだけ受付する。本文は前後の空白を除去して厳密に検査し、本文途中の改行、未知のコマンド、`migrate`、`sync`への検索語付与は拒否する。検索語は `search-check` のときだけ1〜200文字。本文をシェルに直接展開しない。受理後は手動実行と共通の `run-arbw-n8n.yml` を呼び、同じ `arbw-n8n-run` concurrency group（`cancel-in-progress: false`）を使う。

## Schedule と禁止帯

統合版 `ARBW` の **Schedule Trigger（`Daily 01:00 JST`）は有効**で、毎日 **01:00 JST（Asia/Tokyo）** に1回起動する。cronは `0 1 * * *`、`trigger_type=scheduled`。全サイト合算の `candidate_limit=20` と `article_time_budget_ms=600000` を適用し、残件は翌日以降へ繰り越す。記事開始前の時間窓ガードは `docs/design/deltas/ARBW_SYNC_TIME_WINDOW_20261116.md` D1〜D6 に従う。

手動／コメントからの実行は、ASFNPS投稿帯のため **JST 07:20〜07:35、12:20〜12:35、19:20〜19:35** に開始すると拒否する。この拒否理由も安全な結果Artifactへ記録し、受理したコメント経路では返信する。

## 実行手順と確認

手動の場合は Actions の `ARBW | n8n Workflow手動実行` で `main` を選び、`sync`・`migrate`・`search-check` を指定する。`search-check` は必ず非機密の検索語を入力する。結果は `arbw-run-result.json` で確認する。同期の失敗時は既存のnonce照合により該当n8n実行を特定し、`sync_diagnostics` がマスクした失敗ノード情報をArtifactに記録する。

コメントの場合は同じリポジトリの Issue／PR に `/arbw-run sync` または `/arbw-run search-check 釣りのコツ` と単独で投稿する。受付されないコメントにはリアクション・返信を付けない。受付後は👀が付き、実行後には同じスレッドで成功／失敗、Actions URL、マスク済みJSONを確認する。

配備は、`main` へオーナーがマージしたPRのうちworkflow定義等の対象ファイルを更新した場合に、既存の `deploy-arbw-n8n.yml` が担当する。**この文書の改訂自体は配備や実行を起動しない**。秘密情報、Authorizationヘッダ、Webhookトークンの値を報告・Artifactへ含めない。

## 統合版 `ARBW`（Issue #154、PR #161 から）

6本の Workflow を1本の `ARBW`（`manufacturing/n8n/arbw/wf_arbw.json`、48ノード）にまとめた。入口のパスと認証は6本と同じなので、呼ぶ側（Actions・RCAO・SHAMAN）は変えなくてよい。

| 入口 | パス | 認証 |
| --- | --- | --- |
| sync（Schedule 01:00 JST と Webhook） | `arbw-sync` | `ARBW / Run Webhook` |
| migrate | `arbw-migrate` | `ARBW / Run Webhook` |
| search | `v1/knowledge/search` | `ARBW / Search Caller` |
| 記事の一覧・全文 | `v1/knowledge/articles`・`v1/knowledge/articles/body` | `ARBW / Search Caller` |
| 記事の一覧・全文（サブワークフロー） | Execute Workflow で `ARBW` を呼び、`operation` に `article_list` か `article_body` を渡す | n8n の中だけ |
| keyword-worker | `arbw-keyword-worker` | `ARBW / Run Webhook` |

**配備**（`deploy_arbw_n8n.py`）：統合版の値と Credential を入れて検査したあと、統合版を公開する。

**旧6本の削除**（PR #164）：PR #161 で公開を止めた6本は、統合版の実機確認（T1〜T5）が済んだあと、PR #164 のマージ時の配備で n8n から削除する（`cleanup_arbw_n8n.py`、PR #137 の先例）。対象は、#161 の配備ログ（run 47266028345）にある6組の ID と名前だけで、両方が一致しないものは消さない。配備が成功したときだけ、次の3つのステップを順に行う。

1. **棚卸しとバックアップ書き出し**（`--phase backup`）：読み取りだけで、次のことを確かめる。1つでも外れたら失敗し、何も消さない。
   - 6組の ID と名前が、一覧でそれぞれ1件だけあり、個別の GET でも同じであること。
   - 6本が公開停止中であること。
   - 6本に、状態が running、waiting、new の実行がないこと。
   - 統合版 `ARBW` が1件だけあり、公開中であること。

   確かめたら、6本の定義と manifest（各ファイルの sha256）を書き出す。
2. **Artifact 保存**：`arbw-n8n-cleanup` を90日保存で上げる。このステップが成功し、Artifact の ID が出たときだけ、次の削除のステップが動く。前のステップの失敗、キャンセル、保存の失敗のときは、削除は動かない。
3. **削除**（`--phase delete`）：
   - 書き出したバックアップと manifest が合っているかを照合する。
   - 1のすべての検査をもう一度行う。
   - 1本ずつ、削除の直前に読み直して、次のことを確かめてから消す：ID、名前、内容の sha256 がバックアップと同じであること、公開停止中であること、終わっていない実行がないこと。
   - 最後に一覧を取り直して、6つの ID がなくなったことと、`ARBW` が公開中のままであることを確かめる。
   - 結果（削除したもの、残ったもの、最後の確認）は、Artifact `arbw-n8n-cleanup-result` に保存する。

**運用の決まり**：PR #164 のマージから削除の終了までは、旧6本を手で実行したり編集したりしない。実行や編集があると、削除の検査で止まり、何も消さずに失敗する。

**途中で止まったとき**：`arbw-n8n-cleanup-result` の `deleted` と `remaining` で、どこまで消えたかが分かる。残ったものは公開停止中のままなので、入口のパスにも定時の実行にも影響しない。残りは、`remaining` の ID だけを対象にした一回限りの PR で消す。バックアップは、最初の削除より前に保存済みの `arbw-n8n-cleanup` にある。

6本の定義ファイル（`manufacturing/n8n/wf_*.json` と、6本だけが使っていた Code ノードの JS）と、6本を配備する作り（`LAYOUT = "six"`）も、同じ PR で外した。

**切り戻し**：旧6本には、もう1行の PR では戻せない。統合版に問題が出たときは、統合版を直す PR を出す（PR #162 の先例）。どうしても6本に戻すときは、次のどちらかを行う。

- 90日以内：Artifact `arbw-n8n-cleanup` の6本の JSON（ノード、接続、設定。配備時の値と、ノードごとの Credential の参照を含む）を n8n に取り込む。統合版 `ARBW` の公開を止めてから6本を公開する（入口のパスが同じなので、同時には公開できない）。過去の実行履歴は、このバックアップには含まれないので戻らない。
- それ以降：PR #164 を revert して6本の定義と `LAYOUT` を戻し、`LAYOUT = "six"` にした PR をマージする。

0017 は関数を足すだけで、6本は使わないので戻さない。

**止まった run**：統合版は記事のロックを持たないので、`RUNNING` のまま止まった run は次の同期を妨げない。記録を整理するときは、db_sync で `SELECT arbw.finish_sync_run_guarded('<execution_id>','FAILURE',0,0,0,1,0);` を実行する。
