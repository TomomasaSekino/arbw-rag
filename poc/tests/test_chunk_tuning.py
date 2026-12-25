"""Tests for the Phase 2 DOPEN-01 candidate derivation and measurement.

PoC Plan section 8.1 derives the size caps from the real article's section
lengths and the overlap from its paragraph lengths. Section 9 Phase 2 measures
each configuration so clearly unusable ones can be dropped before Phase 3.
"""
from math import ceil

import pytest

from arbw_poc import chunk_tuning
from arbw_poc.text import chunk_text, extract_logical_blocks


def article_html(section_lengths: tuple[int, ...] = (300, 700, 1500)) -> str:
    parts = []
    for index, length in enumerate(section_lengths):
        parts.append(f"<h2>Heading {index}</h2>")
        parts.append(f"<p>{'x' * length}</p>")
    return "".join(parts)


def test_sections_flatten_back_to_the_ingest_logical_blocks() -> None:
    """Pins the Phase 2 grouping against the production block extraction."""
    html = article_html()
    sections = chunk_tuning.extract_logical_sections(html)
    flattened = [block for section in sections for block in section]
    assert flattened == extract_logical_blocks(html)


def test_section_lengths_ignore_empty_sections() -> None:
    html = "<h2>Empty</h2><h2>Filled</h2><p>abcde</p>"
    lengths = chunk_tuning.section_lengths(chunk_tuning.extract_logical_sections(html))
    assert lengths == [len("Filled") + 2 + 5]


def test_candidate_overlap_is_capped_at_a_fifth_of_the_size() -> None:
    paragraphs = [900, 900, 900]
    overlap = chunk_tuning.candidate_overlap(paragraphs, 800)
    assert overlap % chunk_tuning.OVERLAP_ROUNDING == 0
    assert overlap <= int(800 * chunk_tuning.OVERLAP_CAP_RATIO)
    assert overlap < 800


def test_candidate_overlap_rounds_the_median_up_to_fifty() -> None:
    assert chunk_tuning.candidate_overlap([110, 130, 170], 2000) == 150


def test_measurement_reports_the_phase2_quantities() -> None:
    html = article_html()
    normalized = "\n\n".join(extract_logical_blocks(html))
    configuration = chunk_tuning.ChunkConfiguration(
        config_id="chunk800-overlap0", chunk_size=800, chunk_overlap=0
    )
    measured = chunk_tuning.measure_configuration(normalized, configuration)

    expected = chunk_text(normalized, 800, 0)
    assert measured["config_id"] == "chunk800-overlap0"
    assert measured["chunk_size"] == 800
    assert measured["chunk_overlap"] == 0
    assert measured["chunk_count"] == len(expected)
    assert measured["embedding_count"] == len(expected)
    assert measured["character_total"] == sum(len(c.content) for c in expected)
    assert measured["character_min"] == min(len(c.content) for c in expected)
    assert measured["character_max"] == max(len(c.content) for c in expected)
    assert measured["overlap_duplicated_characters"] == 0
    assert measured["model_id"] == chunk_tuning.FIXED_MODEL_ID
    assert measured["dimensions"] == chunk_tuning.FIXED_DIMENSIONS


def test_measurement_counts_overlap_duplication() -> None:
    normalized = "y" * 5000
    without = chunk_tuning.measure_configuration(
        normalized,
        chunk_tuning.ChunkConfiguration("chunk800-overlap0", 800, 0),
    )
    with_overlap = chunk_tuning.measure_configuration(
        normalized,
        chunk_tuning.ChunkConfiguration("chunk800-overlap100", 800, 100),
    )
    assert without["overlap_duplicated_characters"] == 0
    assert with_overlap["overlap_duplicated_characters"] > 0
    assert with_overlap["chunk_count"] >= without["chunk_count"]
    assert (
        with_overlap["character_total"] - without["character_total"]
        == with_overlap["overlap_duplicated_characters"]
    )


def test_measurement_never_carries_article_text() -> None:
    normalized = "secret article body marker\n\nanother paragraph"
    measured = chunk_tuning.measure_configuration(
        normalized, chunk_tuning.ChunkConfiguration("chunk800-overlap0", 800, 0)
    )
    import json

    serialized = json.dumps(measured, ensure_ascii=False)
    assert "secret article body marker" not in serialized
    assert set(measured) == chunk_tuning.MEASUREMENT_FIELDS


def test_capacity_extrapolation_uses_the_plan_baseline() -> None:
    measured = chunk_tuning.measure_configuration(
        "z" * 16_000, chunk_tuning.ChunkConfiguration("chunk800-overlap0", 800, 0)
    )
    capacity = chunk_tuning.extrapolate_capacity(measured)
    assert capacity["reference_articles"] == chunk_tuning.CAPACITY_ARTICLES
    assert capacity["reference_characters_per_article"] == chunk_tuning.CAPACITY_CHARACTERS
    assert capacity["projected_chunk_count"] == measured["chunk_count"] * 1_000
    assert capacity["projected_vector_bytes"] == (
        measured["embedding_count"] * 1_000 * chunk_tuning.FIXED_DIMENSIONS * 4
    )
    assert capacity["measured_characters"] == 16_000


def test_capacity_extrapolation_notes_oversized_articles() -> None:
    small = chunk_tuning.extrapolate_capacity(
        chunk_tuning.measure_configuration(
            "z" * 16_000, chunk_tuning.ChunkConfiguration("chunk800-overlap0", 800, 0)
        )
    )
    large = chunk_tuning.extrapolate_capacity(
        chunk_tuning.measure_configuration(
            "z" * 40_000, chunk_tuning.ChunkConfiguration("chunk800-overlap0", 800, 0)
        )
    )
    assert small["exceeds_reference_length"] is False
    assert large["exceeds_reference_length"] is True


def test_tuning_dataset_is_the_only_accepted_kind_for_phase2() -> None:
    """Phase 2 must not open the acceptance set (PoC Plan section 9 Phase 2 step 6)."""
    assert chunk_tuning.PHASE2_DATASET_KIND == "tuning"
    assert chunk_tuning.PHASE2_QUERY_COUNT == 6


def test_phase2_refuses_an_acceptance_dataset(tmp_path) -> None:
    import json

    dataset = {"dataset_kind": "acceptance", "dataset_version": "v1", "queries": []}
    path = tmp_path / "acceptance.json"
    path.write_text(json.dumps(dataset), encoding="utf-8")
    with pytest.raises(ValueError, match="tuning"):
        chunk_tuning.load_tuning_dataset(path)


def test_percentile_helper_is_the_shared_nearest_rank_implementation() -> None:
    from arbw_poc.evaluate import percentile_nearest_rank

    assert chunk_tuning.percentile_nearest_rank is percentile_nearest_rank
    assert ceil(0.5 * 4) == 2


def derived_sizes(html: str) -> list[int]:
    return chunk_tuning.candidate_sizes(
        chunk_tuning.section_lengths(chunk_tuning.extract_logical_sections(html))
    )


def derived_paragraphs(html: str) -> list[int]:
    return chunk_tuning.paragraph_lengths(chunk_tuning.extract_logical_sections(html))


def test_candidate_sizes_are_only_the_three_derived_percentiles() -> None:
    sizes = chunk_tuning.candidate_sizes([120, 340, 560, 780, 1010])
    assert 1 <= len(sizes) <= len(chunk_tuning.SIZE_PERCENTILES)
    assert sizes == sorted(set(sizes))
    for size in sizes:
        assert size % chunk_tuning.SIZE_ROUNDING == 0


def test_baseline_is_never_forced_into_the_candidate_sizes() -> None:
    """PoC Plan section 8.1 derives C50/C75/C90; nothing else is added."""
    sizes = chunk_tuning.candidate_sizes([100, 120, 140, 160, 180])
    assert chunk_tuning.BASELINE_CHUNK_SIZE not in sizes
    assert sizes == [200]


def test_equal_percentiles_are_deduplicated() -> None:
    assert chunk_tuning.candidate_sizes([500, 500, 500, 500]) == [500]


def test_every_derived_size_has_both_overlap_conditions() -> None:
    html = article_html((300, 900, 1500, 2500, 3500))
    sizes = derived_sizes(html)
    paragraphs = derived_paragraphs(html)
    configurations = chunk_tuning.build_configurations(html)

    by_size: dict[int, set[int]] = {}
    for item in configurations:
        by_size.setdefault(item.chunk_size, set()).add(item.chunk_overlap)

    assert set(by_size) == set(sizes)
    for size, overlaps in by_size.items():
        expected = {chunk_tuning.BASELINE_OVERLAP, chunk_tuning.candidate_overlap(paragraphs, size)}
        assert overlaps == expected
        assert chunk_tuning.BASELINE_OVERLAP in overlaps


def test_deduplicated_sizes_still_get_both_overlaps() -> None:
    html = article_html((900, 900, 900))
    sizes = derived_sizes(html)
    assert len(sizes) == 1, "fixture must collapse to a single size"
    configurations = chunk_tuning.build_configurations(html)
    overlaps = {item.chunk_overlap for item in configurations}
    assert chunk_tuning.BASELINE_OVERLAP in overlaps
    assert overlaps == {
        chunk_tuning.BASELINE_OVERLAP,
        chunk_tuning.candidate_overlap(derived_paragraphs(html), sizes[0]),
    }


def test_configurations_never_exceed_six() -> None:
    for fixture in (
        (300, 900, 1500, 2500, 3500),
        tuple(range(100, 3000, 137)),
        (900, 900, 900),
    ):
        configurations = chunk_tuning.build_configurations(article_html(fixture))
        assert len(configurations) <= chunk_tuning.MAX_CONFIGURATIONS
        identifiers = [item.config_id for item in configurations]
        assert len(identifiers) == len(set(identifiers))
        for item in configurations:
            assert item.config_id == f"chunk{item.chunk_size}-overlap{item.chunk_overlap}"
            assert 0 <= item.chunk_overlap < item.chunk_size


def test_baseline_is_not_inserted_into_the_configurations() -> None:
    """The Phase 1 baseline stays a reference value, not a derived candidate."""
    html = article_html((100, 120, 140, 160, 180))
    assert chunk_tuning.BASELINE_CHUNK_SIZE not in derived_sizes(html)
    identifiers = [item.config_id for item in chunk_tuning.build_configurations(html)]
    assert chunk_tuning.BASELINE_CONFIG_ID not in identifiers


def test_phase1_baseline_remains_available_as_a_reference() -> None:
    assert chunk_tuning.PHASE1_REFERENCE.config_id == chunk_tuning.BASELINE_CONFIG_ID
    assert chunk_tuning.PHASE1_REFERENCE.chunk_size == 800
    assert chunk_tuning.PHASE1_REFERENCE.chunk_overlap == 0
