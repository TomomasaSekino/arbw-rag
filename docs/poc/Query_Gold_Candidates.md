# Query／Gold候補

## 状態

- 実WordPress記事: tuning 6記事およびacceptance 20記事を確認済み
- 作成者: Codex
- tuning6: 作成済み
- acceptance20: 作成済み
- tuning6独立レビュー: ChatGPT（承認済み）
- tuning6最終承認: Human（承認済み）
- acceptance20独立レビュー: ChatGPT（承認済み）
- acceptance20最終承認: Human（承認済み）
- Phase 3正式実測: 実施可能

正式なQuery本文、Gold記事ID、Gold chunk identity、根拠、不正解境界は`docs/poc/query-gold/tuning.json`と`docs/poc/query-gold/acceptance.json`だけに保持する。記事本文、chunk本文、raw HTML、normalized text、vectorはRepositoryへ保存しない。Goldは検索結果を参照せず、確認した実記事本文から決定した。

正式評価用JSONは`dataset_kind`、`dataset_version`、`dataset_sha256`、`queries`、`approvals`を持つ。各Queryには一意なID、種別、空でない本文、Gold記事ID、Goldチャンクの記事ID・index・SHA-256、根拠、不正解境界条件、作成者を必須とする。独立レビュー者ChatGPTと最終承認者Humanは同一version・同一SHA-256へ承認を付与する。SHA-256は`dataset_kind`、`dataset_version`、`queries`から構成するcanonical JSON（UTF-8、キー昇順、空白なし）の値とし、検索結果確認後にQuery／Goldを変更すると既存承認は無効になる。

## tuning6

| 区分 | 直接的な語句 | 言い換え・表記揺れ | 複数概念 | 合計 |
|---|---:|---:|---:|---:|
| 調整用 | 2 | 2 | 2 | 6 |

- dataset version: `tuning-v1`
- dataset SHA-256: `862dfeacefe587ee8257e71720a8ded7e0d943b904a319cb393b00467d5f35fc`
- Gold article ID分布: `358=1, 1019=1, 1039=1, 1338=1, 1721=1, 1766=1`
- Gold chunk参照baseline: runtime settings由来の`chunk800-overlap0`
- Phase 2の主判定: `gold_article_ids`
- ChatGPT independent review: 承認済み
- Human approval: 承認済み

## acceptance20

| 区分 | 直接的な語句 | 言い換え・表記揺れ | 複数概念 | 合計 |
|---|---:|---:|---:|---:|
| 受入用 | 7 | 7 | 6 | 20 |

- dataset version: `acceptance-v1`
- dataset SHA-256: `53fcf4215b234a12079655661d8d781ff232631fb18dd70a8f3a568627e84ae1`
- Gold article ID分布: `362=1, 399=1, 1004=1, 1026=1, 1032=1, 1052=1, 1073=1, 1090=1, 1126=1, 1136=1, 1153=1, 1202=1, 1289=1, 1331=1, 1430=1, 1471=1, 1636=1, 1664=1, 1728=1, 1741=1`
- Gold chunk参照baseline: runtime settings由来の`chunk800-overlap0`
- ChatGPT independent review: 承認済み（`approved=true`）
- Human approval: 承認済み（`approved=true`）
- Phase 3正式実測: 実施可能

Gold chunkは既存の`extract_logical_blocks`／`normalize_html`／`chunk_text`／`gold_scaffold`と同じ処理条件で、Queryへ実際に答える位置を確認して決定した。PR #31のsafe scaffoldが示したchunk 0をGoldとして流用していない。
