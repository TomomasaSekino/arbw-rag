# WIEMSAR C2 — 公開完成ページの捕捉

2026-12-25 JST / [WIEMSAR #8](https://github.com/TomomasaSekino/WIEMSAR/issues/8)
入力契約: [E1a](https://github.com/TomomasaSekino/WIEMSAR/blob/main/docs/E1A_SNAPSHOT_CONTRACT.md)、
[A3雑](https://github.com/TomomasaSekino/WIEMSAR/blob/main/docs/A3_SITE_B.md)・
[A3研](https://github.com/TomomasaSekino/WIEMSAR/blob/main/docs/A3_SITE_A.md)。

## 実装範囲

`manufacturing/publication/capture.py` は完成ページの匿名HTTPS GETを、既存RAG同期とは独立して行う。
WordPress REST本文の再取得、Embedding生成、DB更新、n8n/本番デプロイは行わない。
C2はHTMLのバイト列・SEO・参照候補の捕捉まで。DBとの版照合・保存はN1、素材の取得・版管理はE3a、
公開可否と変換はC3、旧URL等はC9、全URLの再現試験はN2/C13。実体を公開配信しない。

- A3のサイト別公開台帳を読み、公開記事/固定ページの件数とID・URL対応を確認。
  同期対象のhome/post/page/index（分類・タグ・HTMLサイトマップ）を抽出する。
  GSC等の参照のみ・XML等の別種別は除外して集計し、配信対象を推定しない。
- サイト別の固定公開オリジンの匿名GETのみ。同一オリジンのリダイレクトを履歴付きで扱う。
  外部オリジン・管理画面・認証・クエリ付き旧経路・非公開記事は取得対象外。
  HTTP 200・text/html・UTF-8・サイズ上限16MiB・完全なHTML構造を検査する。
  取得先からのCookieを保存・再送しない。ブラウザ実行や素材の追加GETはしない。
- HTMLの生バイトをSHA-256付きで保存。タイトル、meta、canonical/alternate/prev/next等、
  JSON-LD、リンク、画像src/srcsetと遅延属性、CSS/JS、フォント、CSS内のurl/import、
  インラインJS中の静的素材URL候補、外部参照・フォームを列挙する。
  参照ごとの原値（HTML属性の場合はHTMLエンティティ解決後）、解決URL、基点、
  属性、種別、表示候補記述子、scopeとoccurrence_keyを記録する。
  HTML原本には属性の正確な原表記を保持する。動的に計算されるURLや外部CSS/JS内部参照はE3a/N2で追補。
- capture_idはUUID。HTMLとメタデータは新規privateディレクトリに保存し既存版を上書きしない。
  公開資格は常にfalse。既存記事世代の対応は台帳IDだけで確定せずN1で照合。
  台帳のmodified_gmtは取得時点の現行WP版を保証しないのでinventory由来と明示する。
  `batch.json` は経路単位の成功/失敗・capture ID・SHA、`summary.json` は集計のみ。
  途中失敗でも成功捕捉を破棄せず、全件成功以外は終了コード1。公開物を変更しない。

## 実行契約

依存: Python 3.12以上の標準ライブラリ。現行lunaの専用ARBW CI Python 3.13でも実行可能。
入力はWIEMSAR A3の確定台帳JSON。出力はGit checkout外の新規privateディレクトリ（0700、ファイル0600）。
初期検証はサイトごとhome/post/page/index各1件を選択し、`--sample` を外して初回捕捉全件に移行する。
連続GETはサイトごと逐次実行し最小0.35秒の間隔、30秒の通信タイムアウトを設定する。
標準出力は件数・種別・サイズ・固定エラーコードのみで、タイトル・HTML・参照URLやCookieは出さない。
出力先に事前作成済みバッチを指定しない。生HTMLやbatch/capture JSONをGitHub・Actions artifactへ送らない。
実機の永続保管・同期の開始はN1で管理する。

```sh
# WIEMSARの台帳を参照できるローカル作業環境で実行
umask 077
base=$(mktemp -d)
python manufacturing/publication/capture.py \
  --inventory /path/to/a3-sitea-inventory-20261224.json \
  --output "$base/sitea" --sample
# 受入の完了後、試験データは削除（永続保管はN1）
rm -rf "$base"
```

検証: `python -m unittest discover -s manufacturing/tests -p test_publication_capture.py -v`
（既存CIのpytestでも収集可能）。実サイトの初期捕捉結果はWIEMSAR #8に集計だけを記録する。


## Claudeレビュー参考指摘への追補（c2-v2）

#169でマージ可となった後の参考指摘5点を同じC2の追加PRで対応する。
エスケープされたJS/JSON-LDの素材候補、拡張子なしのCSS import、url()形式の遅延背景、
重複属性のブラウザ準拠、閉じ括弧のない長いCSS URLの処理を補強。
原本は上書きせず、再解析は規則版をc2-v2に変更する。
単体試験として上記5点とJSON-LDの候補抽出を各1件追加する。


## c2-v3：候補の後退を防ぐ

#170の参考指摘に対し、旧版のJS URL探索の境界規則を維持（スラッシュのデコードのみ追加）。
HTML/CSS文字列内の引用符付きURL、コメント中のアポストロフィ、長い不完全JSを回帰検査する。
JSON-LDの不正サロゲートを含む文字列は素材URLにせず、原JSON-LDを保持してバッチ処理を継続する。
拡張子なし引用符付きCSS importは空白なしの形式も候補化する。
ブラウザが無効と扱う引用符なしCSS URLの空白・引用符・未閉鎖形式は候補にしない。
