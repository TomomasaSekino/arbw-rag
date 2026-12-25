# PoC evidence

このディレクトリには、記事本文、全文Query、Embeddingベクトル、認証情報を含まない実行メタデータだけを保存する。各証跡にはrun ID、対象Git commit、config ID、取得日時、実行コマンド、終了コード、VM状態を付与する。`verify_evidence.py`で対象commitとの完全一致と必須メタデータを検証する。Repository全体で鍵・認証情報・Secret実値・記事本文・Embeddingベクトルを検査し、全文Queryは明示allowlistの正式なQuery／Gold管理ファイルだけに許可する。Query／Gold allowlistでも記事本文とEmbeddingベクトルは禁止する。正式な品質・性能実測の証跡は、Query／GoldのChatGPT独立レビューとHuman承認後に別runとして追加する。

Luna Machine Verificationのstdout／stderrはGitHub Actions run logとLunaローカル作業ログへ保持する。既存runログ一式と`runtime.env`はLunaローカルだけに保持し、Actions artifactやこのディレクトリへ保存しない。現段階でGit管理する実機検証証跡は`environment.json`と`smoke-path.json`だけとする。

- `smoke-path.json`: 合成データによる Query → ローカルEmbedding HTTP → pgvector → ARBW HTTP の経路確認
- `environment.json`: 固定モデル条件、Python、主要package、VM状態の環境証跡
- WordPress REST APIの実環境確認は接続先と認証情報の注入後に行い、記事本文はLuna内だけに保持する。
- `WordPress Real Article Smoke`の実記事証跡はこのディレクトリへ保存せず、Lunaローカルの`$HOME/arbw-poc-evidence/wordpress-real-article/<run id>/`だけに保持する。`verify_wordpress_evidence.py`が非機密metadataのallowlistで検証する。
- PR headと異なる旧証跡は合格根拠に使用しない。
