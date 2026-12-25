import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx


DEFAULT_TIMEOUT_SECONDS = 60.0
MAX_TIMEOUT_SECONDS = 180.0
DEFAULT_RETRY_BACKOFF_SECONDS = 2.0
DEFAULT_MAX_ATTEMPTS = 3

# Only transient timeouts are retried. A GET that reached WordPress and came
# back with a status is an answer, not a transient fault, so it is never retried.
RETRYABLE_TIMEOUTS = (httpx.ReadTimeout, httpx.ConnectTimeout)


@dataclass(frozen=True)
class WordPressArticle:
    article_id: int
    url: str
    title_html: str
    content_html: str
    category_ids: tuple[int, ...]
    tag_ids: tuple[int, ...]
    modified_at: datetime
    fetched_at: datetime


class WordPressClient:
    def __init__(
        self,
        base_url: str,
        username: str | None = None,
        app_password: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._posts_url = f"{self._base_url}/wp-json/wp/v2/posts"
        self._auth = (username, app_password) if username and app_password else None
        self._timeout = timeout_seconds
        self._retry_backoff = retry_backoff_seconds
        self._max_attempts = max(1, max_attempts)

    async def _get_with_retry(
        self, client: httpx.AsyncClient, params: dict[str, Any]
    ) -> httpx.Response:
        """GET the posts endpoint, retrying only transient timeouts.

        Waits retry_backoff_seconds * attempt between tries (linear backoff).
        Once max_attempts is exhausted the original timeout is re-raised, so
        ingest records it as the failure error_type instead of retrying forever.
        """
        for attempt in range(1, self._max_attempts + 1):
            try:
                return await client.get(self._posts_url, params=params)
            except RETRYABLE_TIMEOUTS:
                if attempt == self._max_attempts:
                    raise
                await asyncio.sleep(self._retry_backoff * attempt)
        raise RuntimeError("retry loop ended without a response")

    async def fetch_published(self, limit: int) -> list[WordPressArticle]:
        params: dict[str, Any] = {
            "status": "publish",
            "per_page": min(limit, 100),
            "page": 1,
            "orderby": "id",
            "order": "asc",
            "_fields": "id,link,title,content,categories,tags,modified_gmt",
        }
        articles: list[WordPressArticle] = []
        async with httpx.AsyncClient(
            timeout=self._timeout, auth=self._auth, follow_redirects=False
        ) as client:
            while len(articles) < limit:
                response = await self._get_with_retry(client, params)
                # Status validation stays outside the retry: a 4xx/5xx is a
                # decision from WordPress, so it fails the run on the first GET.
                response.raise_for_status()
                page = response.json()
                if not page:
                    break
                for item in page:
                    articles.append(
                        WordPressArticle(
                            article_id=int(item["id"]),
                            url=str(item["link"]),
                            title_html=str(item["title"]["rendered"]),
                            content_html=str(item["content"]["rendered"]),
                            category_ids=tuple(int(value) for value in item.get("categories", [])),
                            tag_ids=tuple(int(value) for value in item.get("tags", [])),
                            modified_at=datetime.fromisoformat(f"{item['modified_gmt']}+00:00"),
                            fetched_at=datetime.now(timezone.utc),
                        )
                    )
                    if len(articles) >= limit:
                        break
                total_pages = int(response.headers.get("X-WP-TotalPages", "1"))
                if params["page"] >= total_pages:
                    break
                params["page"] += 1
        return articles
