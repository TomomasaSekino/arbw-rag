import pytest
import respx
import httpx

from arbw_poc.wordpress import WordPressClient


@respx.mock
async def test_fetch_published_uses_rest_api() -> None:
    route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        return_value=httpx.Response(
            200,
            headers={"X-WP-TotalPages": "1"},
            json=[
                {
                    "id": 10,
                    "link": "https://wp.example/post/10",
                    "title": {"rendered": "Title"},
                    "content": {"rendered": "<p>Body</p>"},
                    "categories": [2, 3],
                    "tags": [7],
                    "modified_gmt": "2026-09-01T00:00:00",
                }
            ],
        )
    )
    articles = await WordPressClient("https://wp.example").fetch_published(1)
    assert route.called
    assert articles[0].article_id == 10
    assert articles[0].category_ids == (2, 3)
    assert articles[0].tag_ids == (7,)
    assert "categories" in str(route.calls.last.request.url)
    assert "tags" in str(route.calls.last.request.url)


@respx.mock
async def test_fetch_published_is_read_only_and_does_not_follow_redirects() -> None:
    route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        return_value=httpx.Response(
            200,
            headers={"X-WP-TotalPages": "1"},
            json=[
                {
                    "id": 10,
                    "link": "https://wp.example/post/10",
                    "title": {"rendered": "Title"},
                    "content": {"rendered": "<p>Body</p>"},
                    "categories": [],
                    "tags": [],
                    "modified_gmt": "2026-09-01T00:00:00",
                }
            ],
        )
    )
    await WordPressClient("https://wp.example/", "user", "app password").fetch_published(1)
    assert [call.request.method for call in route.calls] == ["GET"]
    request = route.calls.last.request
    assert request.content == b""
    assert "status=publish" in str(request.url)
    assert "per_page=1" in str(request.url)


@respx.mock
async def test_fetch_published_without_credentials_sends_no_authorization() -> None:
    route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        return_value=httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[])
    )
    assert await WordPressClient("https://wp.example").fetch_published(1) == []
    assert "authorization" not in route.calls.last.request.headers


@respx.mock
async def test_fetch_published_applies_the_configured_timeout() -> None:
    route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        return_value=httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[])
    )
    await WordPressClient("https://wp.example", timeout_seconds=45).fetch_published(1)
    timeout = route.calls.last.request.extensions["timeout"]
    assert timeout["read"] == 45
    assert timeout["connect"] == 45


def post_payload(article_id: int = 10) -> dict:
    return {
        "id": article_id,
        "link": f"https://wp.example/post/{article_id}",
        "title": {"rendered": "Title"},
        "content": {"rendered": "<p>Body</p>"},
        "categories": [2],
        "tags": [7],
        "modified_gmt": "2026-09-01T00:00:00",
    }


@respx.mock
async def test_fetch_published_retries_a_read_timeout_then_succeeds() -> None:
    route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        side_effect=[
            httpx.ReadTimeout("read timed out"),
            httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[post_payload()]),
        ]
    )
    articles = await WordPressClient(
        "https://wp.example", retry_backoff_seconds=0
    ).fetch_published(1)
    assert len(route.calls) == 2
    assert [call.request.method for call in route.calls] == ["GET", "GET"]
    assert articles[0].article_id == 10


@respx.mock
async def test_fetch_published_retries_a_connect_timeout_then_succeeds() -> None:
    route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        side_effect=[
            httpx.ConnectTimeout("connect timed out"),
            httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[post_payload(11)]),
        ]
    )
    articles = await WordPressClient(
        "https://wp.example", retry_backoff_seconds=0
    ).fetch_published(1)
    assert len(route.calls) == 2
    assert articles[0].article_id == 11


@respx.mock
async def test_fetch_published_gives_up_after_the_retry_limit() -> None:
    route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        side_effect=httpx.ReadTimeout("read timed out")
    )
    client = WordPressClient("https://wp.example", retry_backoff_seconds=0, max_attempts=3)
    with pytest.raises(httpx.ReadTimeout):
        await client.fetch_published(1)
    assert len(route.calls) == 3


@respx.mock
async def test_retry_limit_is_bounded_by_default() -> None:
    route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        side_effect=httpx.ConnectTimeout("connect timed out")
    )
    with pytest.raises(httpx.ConnectTimeout):
        await WordPressClient("https://wp.example", retry_backoff_seconds=0).fetch_published(1)
    assert 1 < len(route.calls) <= 5


@pytest.mark.parametrize("status_code", [400, 401, 403, 404, 429])
@respx.mock
async def test_fetch_published_does_not_retry_client_errors(status_code: int) -> None:
    route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        return_value=httpx.Response(status_code, json={"code": "rest_error"})
    )
    client = WordPressClient("https://wp.example", retry_backoff_seconds=0, max_attempts=3)
    with pytest.raises(httpx.HTTPStatusError):
        await client.fetch_published(1)
    assert len(route.calls) == 1


@respx.mock
async def test_fetch_published_does_not_retry_server_errors() -> None:
    route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        return_value=httpx.Response(500, json={"code": "rest_error"})
    )
    client = WordPressClient("https://wp.example", retry_backoff_seconds=0, max_attempts=3)
    with pytest.raises(httpx.HTTPStatusError):
        await client.fetch_published(1)
    assert len(route.calls) == 1


APP_PASSWORD_MARKER = "app-pass" + "word-secret-marker"


@respx.mock
async def test_authorization_survives_a_retry_and_is_never_exposed(caplog) -> None:
    route = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        side_effect=[
            httpx.ReadTimeout("read timed out"),
            httpx.Response(200, headers={"X-WP-TotalPages": "1"}, json=[post_payload()]),
        ]
    )
    with caplog.at_level("DEBUG"):
        await WordPressClient(
            "https://wp.example", "wp-user", APP_PASSWORD_MARKER, retry_backoff_seconds=0
        ).fetch_published(1)
    assert len(route.calls) == 2
    # Every attempt, including the retry, must still be authenticated.
    assert all("authorization" in call.request.headers for call in route.calls)
    assert APP_PASSWORD_MARKER not in caplog.text
    assert "wp-user" not in caplog.text


@respx.mock
async def test_retry_never_logs_the_article_body(caplog) -> None:
    body = "<p>confidential article body marker</p>"
    respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        side_effect=[
            httpx.ReadTimeout("read timed out"),
            httpx.Response(
                200,
                headers={"X-WP-TotalPages": "1"},
                json=[{**post_payload(), "content": {"rendered": body}}],
            ),
        ]
    )
    with caplog.at_level("DEBUG"):
        articles = await WordPressClient(
            "https://wp.example", retry_backoff_seconds=0
        ).fetch_published(1)
    assert articles[0].content_html == body
    assert "confidential article body marker" not in caplog.text


@respx.mock
async def test_fetch_published_never_follows_a_redirect_to_another_host() -> None:
    source = respx.get("https://wp.example/wp-json/wp/v2/posts").mock(
        return_value=httpx.Response(301, headers={"Location": "https://evil.example/steal"})
    )
    elsewhere = respx.get("https://evil.example/steal").mock(
        return_value=httpx.Response(200, json=[])
    )
    client = WordPressClient(
        "https://wp.example", "wp-user", APP_PASSWORD_MARKER, retry_backoff_seconds=0
    )
    with pytest.raises(Exception):
        await client.fetch_published(1)
    assert len(source.calls) == 1
    assert not elsewhere.called
