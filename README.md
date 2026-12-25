# ARBW: a RAG foundation for WordPress articles

ARBW syncs published articles from two WordPress sites every day, splits them into chunks, creates embeddings, and stores them in PostgreSQL with pgvector. Other systems read the articles through authenticated APIs. It has run in production on a self-hosted n8n server since November 2026.

This is a personal project. The public copy is a snapshot of a private repository. Site names, IDs and keywords are replaced with samples.

## How it works

```mermaid
flowchart LR
    WP["WordPress REST API<br/>2 sites"] --> SYNC["Daily sync<br/>compare, chunk, embed"]
    SYNC --> DB[("PostgreSQL 16<br/>+ pgvector")]
    DB --> S["Search API<br/>top 5 chunks"]
    DB --> A["Article APIs<br/>list and full text"]
    GH["GitHub Actions"] -.->|deploy| SYNC
```

Sync, search and article APIs run in one n8n workflow. It replaced six separate workflows in December 2026, and the endpoints stayed the same.

| Endpoint | Returns |
|---|---|
| `POST /webhook/v1/knowledge/search` | Up to five chunks, ranked by exact cosine distance |
| `POST /webhook/v1/knowledge/articles` | All published articles with title, URL and main keyword |
| `POST /webhook/v1/knowledge/articles/body` | Full text of one article |

## Design decisions

- **An incomplete list changes nothing.** Every page of the article list is checked against the total that WordPress reports. If anything is missing, no article on that site is updated or hidden.
- **One article, one transaction.** Text, chunks and embeddings are saved together, then the article switches to the new version. If a step fails, search keeps using the old version.
- **An old run cannot overwrite a newer one.** Runs are ordered by their start records, and a late result from an earlier run is rejected.
- **Unchanged text is not embedded again.** A hash of the body decides whether the embedding API is called.
- **Exact search, not approximate.** With a few hundred articles, there is no need to trade accuracy for speed.
- **The search role cannot change articles.** Sync and search use separate database roles.
- **No credentials in the code.** They stay in n8n.

## Measured results

| Item | Result | Date |
|---|---|---|
| First import | 269 articles, 0 failures, about 4 seconds each | Nov 17, 2026 |
| Search API | 5 results in 994 ms | Nov 17, 2026 |
| Check against the site inventory | 300 articles, all IDs and URLs match | Dec 25, 2026 |
| Automated tests | 1,106 collected: 835 passed, 271 skipped without a database | Dec 25, 2026 |

Database tests run in a separate CI job against a real PostgreSQL with pgvector.

## How it was built

I own the requirements and the final decisions. AI agents (ChatGPT and Claude Code) write the code and review each other's work through pull requests. Design documents came first: requirements, basic design, detailed design, then code. The documents are in Japanese.

## In progress

Capturing finished pages and their assets, to move both sites from WordPress to static delivery.

## Repository

- `manufacturing/`: workflow, SQL, migrations, deployment scripts and tests
- `docs/`: requirements, design documents and operation guides
- `poc/`: the earlier proof of concept and its measurements

The code does not run by itself. It needs an n8n server, PostgreSQL 16 with pgvector, and a Voyage AI account. GitHub Actions is disabled in the public copy.

---

# 日本語

ARBWは、WordPress 2サイトの公開記事を毎日同期し、分割してEmbeddingを作り、PostgreSQLとpgvectorに保存するRAGの検索基盤です。ほかのシステムは、認証付きのAPIから検索・記事一覧・全文を利用します。2026年11月から、自宅のn8nで本番稼働しています。

個人プロジェクトです。公開版は非公開リポジトリの写しで、サイト名・ID・キーワードは見本に置き換えています。

## 設計で決めたこと

- **不完全な一覧では何も変えない**：全ページをWordPressが返す総数と照合し、欠けがあれば、そのサイトの更新も除外も行わない。
- **1記事を1トランザクションで保存**：本文・チャンク・Embeddingをまとめて保存してから切り替える。失敗したら、旧版で検索を続ける。
- **古い実行は新しい結果を上書きできない**：実行の開始順を記録し、遅れて届いた古い結果を拒否する。
- **本文が同じならEmbeddingを作り直さない**：本文のハッシュで判定する。
- **近似ではなく厳密な検索**：数百記事の規模では、速さのために精度を下げる必要がない。
- **検索用のロールは記事を変更できない**：同期用と検索用で、DBのロールを分ける。
- **認証情報をコードに置かない**：n8nで管理する。

## 設計資料

- [要件](docs/01_requirements_current.md)
- [基本設計](docs/design/basic/)、[詳細設計](docs/design/detailed/)
- [設計変更の記録](docs/design/deltas/)
- [運用手順と、Workflow統合の記録](docs/implementation/ARBW_RUN_FROM_ACTIONS.md)

基本設計と詳細設計は、6本のWorkflowだった時点のものです。
