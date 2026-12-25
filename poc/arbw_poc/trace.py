import json
import logging


logger = logging.getLogger("arbw_poc.trace")
logger.setLevel(logging.INFO)


def trace_event(request_id: str, stage: str, **details: object) -> None:
    payload = {"request_id": request_id, "stage": stage, **details}
    logger.info(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def trace_warning(request_id: str, stage: str, **details: object) -> None:
    """Record a condition worth attention that does not stop processing.

    Callers pass non-sensitive scalars only; article text, queries, vectors and
    credentials never belong in a trace payload.
    """
    payload = {
        "request_id": request_id,
        "stage": stage,
        "severity": "warning",
        **details,
    }
    logger.warning(json.dumps(payload, ensure_ascii=False, sort_keys=True))
