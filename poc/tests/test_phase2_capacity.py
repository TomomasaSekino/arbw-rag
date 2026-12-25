from math import ceil

from arbw_poc.chunk_tuning import configuration


def test_capacity_candidates_match_the_four_measured_dopen01_configurations() -> None:
    from arbw_poc.phase2_capacity import CAPACITY_CONFIGURATIONS

    assert CAPACITY_CONFIGURATIONS == (
        configuration(300, 0),
        configuration(300, 50),
        configuration(700, 0),
        configuration(700, 100),
    )


def test_projection_scales_each_storage_component_by_its_population_driver() -> None:
    from arbw_poc.phase2_capacity import project_capacity

    measured = {
        "source_characters": 8_000,
        "article_count": 2,
        "chunk_count": 20,
        "embedding_count": 20,
        "article_table_bytes": 40_000,
        "article_index_bytes": 8_000,
        "chunk_table_bytes": 100_000,
        "chunk_index_bytes": 80_000,
    }
    result = project_capacity("chunk300-overlap0", measured)

    char_scale = (1_000 * 16_000) / 8_000
    article_scale = 1_000 / 2
    assert result["reference_articles"] == 1_000
    assert result["reference_characters_per_article"] == 16_000
    assert result["measured_article_count"] == 2
    assert result["projected_chunk_count"] == ceil(20 * char_scale)
    assert result["projected_embedding_count"] == ceil(20 * char_scale)
    chunk_scale = result["projected_chunk_count"] / 20
    assert result["projected_article_table_bytes"] == ceil(40_000 * char_scale)
    assert result["projected_article_index_bytes"] == ceil(8_000 * article_scale)
    assert result["projected_chunk_table_bytes"] == ceil(100_000 * chunk_scale)
    assert result["projected_chunk_index_bytes"] == ceil(80_000 * chunk_scale)
    assert result["projected_total_bytes"] == (
        result["projected_article_table_bytes"]
        + result["projected_article_index_bytes"]
        + result["projected_chunk_table_bytes"]
        + result["projected_chunk_index_bytes"]
    )


def test_projection_is_not_the_old_raw_times_1000_formula() -> None:
    from arbw_poc.phase2_capacity import project_capacity

    measured = {
        "source_characters": 5_000,
        "article_count": 1,
        "chunk_count": 8,
        "embedding_count": 8,
        "article_table_bytes": 1,
        "article_index_bytes": 1,
        "chunk_table_bytes": 1,
        "chunk_index_bytes": 1,
    }
    result = project_capacity("chunk700-overlap0", measured)
    assert result["projected_chunk_count"] != 8_000
    assert result["projected_chunk_count"] == ceil(8 * (16_000_000 / 5_000))


def test_long_article_summary_reports_only_safe_numeric_metrics() -> None:
    from arbw_poc.phase2_capacity import long_article_record

    record = long_article_record(
        article_id=123,
        source_characters=20_500,
        chunk_count=40,
        duplicated_characters=2_000,
    )
    assert record == {
        "article_id": 123,
        "source_characters": 20_500,
        "chunk_count": 40,
        "overlap_duplicated_characters": 2_000,
    }
    assert "content" not in record
