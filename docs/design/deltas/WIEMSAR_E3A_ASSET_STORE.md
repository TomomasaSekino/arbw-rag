# WIEMSAR E3a — 素材実体・参照元の管理

2026-12-25 JST / [WIEMSAR #9](https://github.com/TomomasaSekino/WIEMSAR/issues/9)
入力: C2のbatch.json・各capture.json・page.html、E1a論理契約。

## 実装

- 指定されたC2のbatchの成功状態、site_id、capture_id、request_key、HTML SHA-256を照合。
  取得せず原HTMLを現行のC2規則で再解析するため、既存の捕捉データも再利用できる。
- 匿名の同一公開オリジンのHTTPS素材GETのみ。画像/CSS/JS/font/mediaの応答型、サイズ、
  Content-Length、redirect先を検査。管理画面、一般PHP、認証・preview等のURLは取得しない。
  サイトAの実HTMLで確認したAFFINGERの公開CSS専用2経路（st-rankcss.php / st-themecss-loader.php）は
  exact path・queryはverのみ・text/css応答に限定して例外捕捉する。PHP本体は取得・配信しない。
  外部参照、inlineデータ、フラグメント、埋込文書と素材を区別して記録し、他サイトの素材を取得しない。
- HTMLの各occurrenceと、CSS実体のurl()/importの各occurrenceを、元記述、base URL、
  解決URL、URLキー、素材SHA-256、参照元capture/素材版に紐付ける。
  CSSの相対パスはCSSの最終応答URLを基点とする。CSS import循環でも同じURLは1バッチ1回。
  query保持、fragmentは取得URLキーから除き、元参照には残す。
- サイト専用のprivate store（0700）に素材をSHA-256で格納。
  URLが異なっても同サイト同バイト列は1実体、同URLで内容が変われば別SHA。
  既存実体はSHAを照合し、原本/manifestを上書きしない。書き込みは新規ファイルの完成後に
  同一ディレクトリ内のexclusive linkで確定。異なるsite_idのstore再利用を拒否する。
- 参照と素材版を不変manifestに保存。過去manifestが参照する旧素材も保持。
  削除判定関数は全manifestのasset/occurrenceを確認し、参照するmanifest IDを返す。
  このPRでは本番素材や旧版を削除しない。releaseからの参照検査はC4/E8で追加する。
- HTTPエラー・MIME不一致・CSS解析失敗は集計し、旧版は維持。
  `complete` はこの入力バッチの素材捕捉結果だけでありサイト全体の公開可否ではない。
  サンプルは常にcomplete=false。既存の404と新規欠損の比較判断はC13で実施する。
  外部JSを実行せず、ブラウザで生成される参照はN2で追補、出力可否はC3で判断する。

## 実行

標準ライブラリPython。Git管理外のprivate領域にC2捕捉結果とstoreを用意する。

```sh
umask 077
python manufacturing/publication/assets.py --captures /private/c2/site --store /private/e3a/site --sample-limit 8
# サンプル制限を外すと入力された全captureの素材を処理する。
```

標準出力は件数・サイズ・状態・固定エラーに限定。原本・参照元のURLや素材実体をGitへ送らない。
既存RAG同期・DB・n8nを変更しない。運用の永続保存・同時実行制御はN1、静的出力先はC3。


## #172 Claudeレビュー参考指摘の追補

直接リンクされた同サイト静的画像/PDF等も、a/areaの元href/source_kind=linkを保持した素材参照として保存する。
通常記事リンクは素材取得対象にしない。httpやwww別名の同サイト候補は外部参照と混同せず、
自動書換え・取得を行わないまま非正規候補エラーとしてC9の実測照合へ渡す。
PHP path-info、セミコロン形式、二重スラッシュも拒否する。空素材や未許可MIMEは固定エラーのまま。
