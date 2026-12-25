from arbw_poc.app import SearchResponse


def test_search_response_exposes_phase3_section_timings() -> None:
    fields = set(SearchResponse.model_fields)
    assert {"embed_ms", "vector_ms", "format_ms", "total_ms"}.issubset(fields)
