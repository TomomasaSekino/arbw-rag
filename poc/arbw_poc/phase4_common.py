from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import math

import httpx

from .chunk_tuning import configuration
from .embedding_client import EmbeddingClient, EmbeddingResponse
from .evaluate import percentile_nearest_rank
from .phase2_runner import ARTICLE_BUDGET_MS


PHASE4_CONFIG = configuration(700, 0)
PHASE4_RESULT_LIMIT = 5
IF05_MEASURED_ROUNDS = 5
FAULT_REPETITIONS = 3
IF03_RETRY_CANDIDATES = (0, 1, 2)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def ceil_to(value: float, quantum: int) -> int:
    return int(math.ceil(value / quantum) * quantum)


def floor_to(value: float, quantum: int) -> int:
    return int(math.floor(value / quantum) * quantum)


def latency_summary(values: list[float]) -> dict:
    if not values:
        raise ValueError("latency population must not be empty")
    return {
        "count": len(values),
        "p50_ms": round(percentile_nearest_rank(values, 0.50), 3),
        "p95_ms": round(percentile_nearest_rank(values, 0.95), 3),
        "p99_ms": round(percentile_nearest_rank(values, 0.99), 3),
        "max_ms": round(max(values), 3),
        "percentile_method": "nearest-rank",
    }


class RecordingEmbeddingClient:
    """Delegate real IF-03 calls while retaining safe per-call timing only."""

    def __init__(self, delegate: EmbeddingClient) -> None:
        self.delegate = delegate
        self.records: list[dict] = []
        self._counts: dict[str, int] = {}

    async def embed(
        self,
        texts: list[str],
        input_type: str,
        request_id: str,
    ) -> EmbeddingResponse:
        call_index = self._counts.get(request_id, 0)
        self._counts[request_id] = call_index + 1
        started_at = utc_now()
        try:
            response = await self.delegate.embed(texts, input_type, request_id)
        except Exception as exc:
            self.records.append(
                {
                    "request_id": request_id,
                    "call_index": call_index,
                    "started_at": started_at,
                    "completed_at": utc_now(),
                    "success": False,
                    "error_type": type(exc).__name__,
                }
            )
            raise
        self.records.append(
            {
                "request_id": request_id,
                "call_index": call_index,
                "started_at": started_at,
                "completed_at": utc_now(),
                "success": True,
                "latency_ms": round(response.latency_ms, 3),
            }
        )
        return response


def retryable(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or 500 <= status <= 599
    return False


class RetryCandidateEmbeddingClient:
    """Phase-4-only wrapper used to compare IF-03 retry candidates."""

    def __init__(self, delegate: EmbeddingClient, retries: int) -> None:
        if retries not in IF03_RETRY_CANDIDATES:
            raise ValueError("unsupported retry candidate")
        self.delegate = delegate
        self.retries = retries
        self.attempts = 0

    async def embed(
        self,
        texts: list[str],
        input_type: str,
        request_id: str,
    ) -> EmbeddingResponse:
        remaining = self.retries
        while True:
            self.attempts += 1
            try:
                return await self.delegate.embed(texts, input_type, request_id)
            except Exception as exc:
                if remaining <= 0 or not retryable(exc):
                    raise
                remaining -= 1
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
                    retry_after = exc.response.headers.get("Retry-After")
                    if retry_after is not None:
                        try:
                            delay = max(0.0, float(retry_after))
                        except ValueError:
                            delay = 0.0
                        if delay:
                            await asyncio.sleep(delay)


def retry_summary(records: list[dict]) -> list[dict]:
    summary: list[dict] = []
    for retries in IF03_RETRY_CANDIDATES:
        rows = [row for row in records if row["retry_count"] == retries]
        success_count = sum(bool(row["success"]) for row in rows)
        summary.append(
            {
                "retry_count": retries,
                "attempt_count": len(rows),
                "success_count": success_count,
                "recovery_rate": round(success_count / len(rows), 6) if rows else 0.0,
            }
        )
    return summary


def choose_if03_retry(
    summary: list[dict],
    max_normal_article_total_ms: float,
    timeout_candidate_ms: int,
) -> tuple[int | None, list[dict]]:
    baseline = next(row for row in summary if row["retry_count"] == 0)
    evaluated: list[dict] = []
    selected: int | None = None
    for row in summary:
        retries = int(row["retry_count"])
        projected_single_transient_ms = (
            max_normal_article_total_ms + retries * timeout_candidate_ms
        )
        improves_recovery = float(row["recovery_rate"]) > float(
            baseline["recovery_rate"]
        )
        within_budget = projected_single_transient_ms <= ARTICLE_BUDGET_MS
        evaluated.append(
            {
                **row,
                "projected_single_transient_ms": round(
                    projected_single_transient_ms, 3
                ),
                "within_article_budget": within_budget,
                "improves_recovery": improves_recovery,
            }
        )
        if selected is None and improves_recovery and within_budget:
            selected = retries
    return selected, evaluated
