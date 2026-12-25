# R3 A03/A04 記事参照API

設計正本: [project_R3 #1](https://github.com/TomomasaSekino/project_R3/issues/1)

A03/A04 は同じ読み取り専用migration 0016と配備経路を使うため、一つのPRで実装する。既存検索APIの挙動は変更しない。認証は既存の ARBW / Search Caller（Header Auth）、DB接続は ARBW / Postgres Search。

| WBS | method / path (webhook) | JSON入力 | 成功応答 |
| --- | --- | --- | --- |
| A03 | POST /webhook/v1/knowledge/articles | {} | result_count, results (7項目の配列) |
| A04 | POST /webhook/v1/knowledge/articles/body | site_id, wp_post_id | title, url, wp_modified_at, body, content_sha256 |

wp_post_id は精度を保持するためA03の出力では文字列。A04は正のbigintの10進文字列またはJS安全整数を受け付ける。A03は全件を site_id, wp_post_id 順で返し、未決定キーワード3列はnull。A04は対象がない場合404（ARTICLE_NOT_FOUND）。不正入力400、非JSON415、DB等の内部エラー500（安全な固定コードのみ）。空一覧は200、results=[]。

DBの公開済み current_generation_id を参照し、search_suppressionを除外する。A03はEmbedding/LLM不要、A04の本文はgeneration_work.raw_body。db_searchにaccountやgeneration_workの直接参照権限は付与せず、db_owner所有のsecurity_barrier付き公開記事専用ビューにSELECTのみ付与する。実行データの保存なし。既存同期、Embedding、検索処理は変更しない。

配備後、migrationをオーナーマージ限定で自動適用する。技術受入試験では実際のSQLとdb_search権限を使い、異なるサイトの同一投稿ID、公開・未公開・旧版・検索除外、キーワード未決定、空一覧、本文ハッシュを検証する。
