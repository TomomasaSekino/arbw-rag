# ARBW n8n ワークフロー後片付け（設計側判断 2026-11-17）

## 設計側判断（2026-11-17）

| 判断 | 仕様 | 実装 |
| --- | --- | --- |
| N1 | 5モデル比較を廃止し Voyage のみ採用。旧定義・deploy/runner/comment起動・preflightから除外。OpenAI/Gemini Credentialは削除しない | comparison JSONと専用テストを削除。WORKFLOWS、CREDENTIALS、EMBEDDING_ENDPOINTS、RUNNABLE_WORKFLOWS、TIMEOUTS、コメント正規表現・Actions選択肢を縮小 |
| N2 | Sync 名称から draft を除く。旧名1件を同一IDで更新し、新旧合計2件以上なら停止。Webhook/Schedule/IDを保持 | LEGACY_NAMES を参照し publish 対象を一意に解決。runner は WORKFLOWS を参照 |
| N3 | PRマージ時1回だけ ARBW workflow を棚卸し。残す3件以外は全件バックアップ後に unpublish と DELETE。上限15、3件不在なら停止 | cleanup_arbw_n8n.py と PR番号限定deploy Actions。artifact arbw-n8n-cleanup を90日保存 |
| N4 | 本設計側判断を差分として記録 | この文書 |

非 ARBW workflow は名前を表示せず件数のみ記録。Credentialは参照のみをJSONに保持し、変更・削除はしない。途中失敗時は manifest.json に部分結果を残し、GitHub Actions の always() で artifact を保存する。PR提出時は本番に触れない。
