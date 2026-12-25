from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch

from fastapi import HTTPException
import httpx
import respx

import arbw_poc.app as app_module

from .config import Settings
from .embedding_client import EmbeddingClient
from .generation import FIXED_DIMENSIONS, FIXED_MODEL_ID
from .ingest import ingest_article
from .phase4_common import (
    FAULT_REPETITIONS,
    IF03_RETRY_CANDIDATES,
    RetryCandidateEmbeddingClient,
)
from .wordpress import WordPressArticle


FAULT_DIGEST = "a" * 64
FAULT_BASE_URL = "http://127.0.0.1:11434"
FAULT_TAGS_URL = f"{FAULT_BASE_URL}/api/tags"
FAULT_EMBED_URL = f"{FAULT_BASE_URL}/api/embed"


def fault_tags_response(digest: str = FAULT_DIGEST) -> httpx.Response:
    return httpx.Response(
        200,
        json={"models": [{"name": FIXED_MODEL_ID, "digest": digest}]},
    )


def fault_success_response(dimensions: int = FIXED_DIMENSIONS) -> httpx.Response:
    response_vectors = [[0.0] * dimensions]
    return httpx.Response(
        200,
        json={"model": FIXED_MODEL_ID, "embeddings": response_vectors},
    )


def fault_effect(case: str):
    if case == "timeout":
        return httpx.ReadTimeout("phase4 injected timeout")
    if case == "connect_failure":
        return httpx.ConnectError("phase4 injected connection failure")
    if case == "http_429":
        return httpx.Response(429, headers={"Retry-After": "0"})
    if case == "http_5xx":
        return httpx.Response(503)
    if case == "http_400":
        return httpx.Response(400)
    if case == "invalid_json":
        return httpx.Response(200, content=b"not-json")
    if case == "dimension_mismatch":
        return fault_success_response(dimensions=FIXED_DIMENSIONS - 1)
    raise ValueError(f"unknown fault case: {case}")


def fault_settings() -> Settings:
    return Settings(
        database_dsn="postgresql://localhost/unused",
        embedding_url=FAULT_BASE_URL,
        embedding_timeout_seconds=1.0,
        embedding_model_digest=FAULT_DIGEST,
        chunk_size=700,
        chunk_overlap=0,
        search_limit=5,
    )


async def if05_once(case: str, repetition: int) -> dict:
    repository_touched = False

    class ForbiddenRepository:
        def __init__(self, _dsn: str) -> None:
            nonlocal repository_touched
            repository_touched = True
            raise AssertionError(
                "vector repository must not be constructed after IF-05 failure"
            )

    embedder = EmbeddingClient(
        FAULT_BASE_URL,
        timeout_seconds=1.0,
        expected_digest=FAULT_DIGEST,
    )
    with respx.mock(assert_all_called=False) as router:
        tags_route = router.get(FAULT_TAGS_URL)
        if case == "generation_condition_mismatch":
            tags_route.mock(return_value=fault_tags_response("b" * 64))
            embed_route = None
        else:
            tags_route.mock(return_value=fault_tags_response())
            embed_route = router.post(FAULT_EMBED_URL).mock(
                side_effect=fault_effect(case)
            )

        with (
            patch.object(app_module, "get_settings", lambda: fault_settings()),
            patch.object(
                app_module,
                "build_embedding_client",
                lambda _settings: embedder,
            ),
            patch.object(app_module, "Repository", ForbiddenRepository),
            patch.object(
                app_module,
                "trace_event",
                lambda *_args, **_kwargs: None,
            ),
        ):
            try:
                await app_module.search(
                    app_module.SearchRequest(
                        query="phase4 synthetic query",
                        limit=20,
                    )
                )
            except HTTPException as exc:
                status_code = exc.status_code
                detail = str(exc.detail)
            else:
                status_code = 200
                detail = "unexpected_success"

        post_attempts = len(embed_route.calls) if embed_route is not None else 0
        tags_attempts = len(tags_route.calls)

    return {
        "case": case,
        "repetition": repetition,
        "http_status": status_code,
        "ierr07": detail.startswith("IERR-07"),
        "embedding_post_attempts": post_attempts,
        "preflight_attempts": tags_attempts,
        "vector_search_executed": repository_touched,
        "data_changed": repository_touched,
    }


async def run_if05_faults() -> list[dict]:
    cases = (
        "timeout",
        "connect_failure",
        "http_429",
        "http_5xx",
        "invalid_json",
        "dimension_mismatch",
        "generation_condition_mismatch",
    )
    records: list[dict] = []
    for case in cases:
        for repetition in range(1, FAULT_REPETITIONS + 1):
            records.append(await if05_once(case, repetition))
    return records


class ProbeRepository:
    def __init__(self) -> None:
        self.replace_calls = 0

    def replace_article(self, *_args, **_kwargs) -> None:
        self.replace_calls += 1


def synthetic_article() -> WordPressArticle:
    now = datetime.now(timezone.utc)
    article_body = "<p>" + ("A" * 760) + "</p><p>" + ("B" * 760) + "</p>"
    return WordPressArticle(
        article_id=-4004,
        url="https://example.invalid/phase4",
        title_html="phase4 synthetic",
        content_html=article_body,
        category_ids=(),
        tag_ids=(),
        modified_at=now,
        fetched_at=now,
    )


async def if03_retry_once(
    fault_case: str,
    retries: int,
    repetition: int,
) -> dict:
    repository = ProbeRepository()
    call_count = 0

    def transient_side_effect(_request: httpx.Request):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            effect = fault_effect(fault_case)
            if isinstance(effect, BaseException):
                raise effect
            return effect
        return fault_success_response()

    base = EmbeddingClient(
        FAULT_BASE_URL,
        timeout_seconds=1.0,
        expected_digest=FAULT_DIGEST,
    )
    candidate = RetryCandidateEmbeddingClient(base, retries)
    with respx.mock(assert_all_called=False) as router:
        router.get(FAULT_TAGS_URL).mock(return_value=fault_tags_response())
        router.post(FAULT_EMBED_URL).mock(side_effect=transient_side_effect)
        try:
            await ingest_article(
                synthetic_article(),
                candidate,
                repository,  # type: ignore[arg-type]
                fault_settings(),
                request_id=(
                    f"phase4:if03:{fault_case}:r{retries}:n{repetition}"
                ),
            )
        except Exception as exc:
            success = False
            error_type = type(exc).__name__
        else:
            success = True
            error_type = None

    return {
        "fault_case": fault_case,
        "retry_count": retries,
        "repetition": repetition,
        "success": success,
        "error_type": error_type,
        "attempt_count": candidate.attempts,
        "repository_replace_calls": repository.replace_calls,
        "partial_commit": (not success and repository.replace_calls != 0),
    }


async def run_if03_retry_faults() -> list[dict]:
    records: list[dict] = []
    for case in ("timeout", "connect_failure", "http_429", "http_5xx"):
        for retries in IF03_RETRY_CANDIDATES:
            for repetition in range(1, FAULT_REPETITIONS + 1):
                records.append(
                    await if03_retry_once(case, retries, repetition)
                )
    return records


async def if03_nonretry_once(fault_case: str, repetition: int) -> dict:
    repository = ProbeRepository()
    base = EmbeddingClient(
        FAULT_BASE_URL,
        timeout_seconds=1.0,
        expected_digest=FAULT_DIGEST,
    )
    candidate = RetryCandidateEmbeddingClient(base, retries=2)
    with respx.mock(assert_all_called=False) as router:
        if fault_case == "generation_condition_mismatch":
            router.get(FAULT_TAGS_URL).mock(
                return_value=fault_tags_response("b" * 64)
            )
            embed_route = None
        else:
            router.get(FAULT_TAGS_URL).mock(return_value=fault_tags_response())
            embed_route = router.post(FAULT_EMBED_URL).mock(
                side_effect=fault_effect(fault_case)
            )
        try:
            await ingest_article(
                synthetic_article(),
                candidate,
                repository,  # type: ignore[arg-type]
                fault_settings(),
                request_id=(
                    f"phase4:if03:nonretry:{fault_case}:n{repetition}"
                ),
            )
        except Exception as exc:
            success = False
            error_type = type(exc).__name__
        else:
            success = True
            error_type = None
        post_attempts = len(embed_route.calls) if embed_route is not None else 0

    return {
        "fault_case": fault_case,
        "repetition": repetition,
        "success": success,
        "error_type": error_type,
        "configured_retry_count": 2,
        "embedding_post_attempts": post_attempts,
        "total_attempt_count": candidate.attempts,
        "repository_replace_calls": repository.replace_calls,
        "partial_commit": repository.replace_calls != 0,
    }


async def run_if03_nonretry_faults() -> list[dict]:
    records: list[dict] = []
    for case in (
        "http_400",
        "invalid_json",
        "dimension_mismatch",
        "generation_condition_mismatch",
    ):
        for repetition in range(1, FAULT_REPETITIONS + 1):
            records.append(await if03_nonretry_once(case, repetition))
    return records
