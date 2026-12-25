"""Phase 2 DOPEN-01 candidate derivation and per-configuration measurement.

PoC Plan section 8.1 derives the size caps from the real article rather than
choosing them: the 50th, 75th and 90th percentiles of the non-empty heading
sections, each rounded up to 100 characters. Overlap is compared at 0 and at the
median paragraph length rounded up to 50 characters, capped at 20% of the size.
Each derived size cap is compared at both overlap conditions, so at most three
sizes yield at most six configurations. The Phase 1 configuration
chunk800-overlap0 is exposed as PHASE1_REFERENCE for comparison only; it is
never injected into the candidate set, because doing so would displace a
derived candidate from the six slots.

Section 9 Phase 2 then measures each configuration from the same article
snapshot. This module computes only counts and sizes; article text never leaves
it. The acceptance set stays closed here: only dataset_kind=tuning is accepted.
"""
from dataclasses import dataclass
import json
from math import ceil
from pathlib import Path

from bs4 import BeautifulSoup

from .dataset import validate_dataset
from .evaluate import percentile_nearest_rank
from .generation import FIXED_DIMENSIONS, FIXED_MODEL_ID
from .text import BLOCK_TAGS, HEADING_TAGS, block_text, chunk_text


BASELINE_CHUNK_SIZE = 800
BASELINE_OVERLAP = 0
BASELINE_CONFIG_ID = f"chunk{BASELINE_CHUNK_SIZE}-overlap{BASELINE_OVERLAP}"

MAX_CONFIGURATIONS = 6
SIZE_ROUNDING = 100
OVERLAP_ROUNDING = 50
OVERLAP_CAP_RATIO = 0.20
SIZE_PERCENTILES = (0.50, 0.75, 0.90)

# PoC Plan section 9 Phase 2 step 4.
CAPACITY_ARTICLES = 1_000
CAPACITY_CHARACTERS = 16_000
VECTOR_BYTES_PER_DIMENSION = 4

# PoC Plan section 9 Phase 2 step 6: the acceptance set stays closed.
PHASE2_DATASET_KIND = "tuning"
PHASE2_QUERY_COUNT = 6

MEASUREMENT_FIELDS = frozenset(
    {
        "config_id",
        "chunk_size",
        "chunk_overlap",
        "chunk_count",
        "embedding_count",
        "character_total",
        "character_min",
        "character_max",
        "character_median",
        "source_characters",
        "overlap_duplicated_characters",
        "model_id",
        "model_revision",
        "dimensions",
    }
)


@dataclass(frozen=True)
class ChunkConfiguration:
    config_id: str
    chunk_size: int
    chunk_overlap: int


def configuration(chunk_size: int, chunk_overlap: int) -> ChunkConfiguration:
    return ChunkConfiguration(
        config_id=f"chunk{chunk_size}-overlap{chunk_overlap}",
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )


# The Phase 1 configuration, kept as a reference point for comparison. It is not
# a DOPEN-01 candidate and never occupies one of the six comparison slots.
PHASE1_REFERENCE = configuration(BASELINE_CHUNK_SIZE, BASELINE_OVERLAP)


@dataclass(frozen=True)
class Section:
    """A heading with the blocks under it, or leading blocks with no heading."""

    has_heading: bool
    blocks: tuple[str, ...]

    def __iter__(self):
        return iter(self.blocks)

    def content_blocks(self) -> tuple[str, ...]:
        return self.blocks[1:] if self.has_heading else self.blocks


def extract_logical_sections(html: str) -> list[Section]:
    """Group the ingest logical blocks into heading-scoped sections.

    Flattening the result reproduces text.extract_logical_blocks exactly, so the
    Phase 2 view of the article cannot drift from what ingest stores.
    """
    soup = BeautifulSoup(html, "html.parser")
    for element in soup(["script", "style", "noscript"]):
        element.decompose()
    sections: list[Section] = []
    current: list[str] = []
    current_has_heading = False
    for element in soup.find_all(list(BLOCK_TAGS)):
        text = block_text(element)
        if not text:
            continue
        is_heading = element.name in HEADING_TAGS
        if is_heading and current:
            sections.append(Section(current_has_heading, tuple(current)))
            current = []
            current_has_heading = False
        if is_heading and not current:
            current_has_heading = True
        current.append(text)
    if current:
        sections.append(Section(current_has_heading, tuple(current)))
    return sections


def section_lengths(sections: list[Section]) -> list[int]:
    """Length of each section that has content under its heading.

    A heading with nothing beneath it is an empty section and is skipped, per
    PoC Plan section 8.1 (non-empty under-heading section length).
    """
    return [
        len("\n\n".join(section.blocks))
        for section in sections
        if section.content_blocks()
    ]


def paragraph_lengths(sections: list[Section]) -> list[int]:
    """Paragraph lengths only; a heading is not a paragraph."""
    return [
        len(block)
        for section in sections
        for block in section.content_blocks()
        if block
    ]


def candidate_sizes(lengths: list[int]) -> list[int]:
    """C50 / C75 / C90 rounded up to 100 characters, duplicates removed.

    Only the derived percentiles are candidates. The Phase 1 baseline is not
    injected here: adding it would displace a derived candidate from the six
    comparison slots.
    """
    sizes: set[int] = set()
    for percentile in SIZE_PERCENTILES:
        if not lengths:
            continue
        value = percentile_nearest_rank([float(item) for item in lengths], percentile)
        rounded = int(ceil(value / SIZE_ROUNDING) * SIZE_ROUNDING)
        if rounded > 0:
            sizes.add(rounded)
    return sorted(sizes)


def candidate_overlap(lengths: list[int], chunk_size: int) -> int:
    """O1: median paragraph length rounded up to 50, capped at 20% of the size."""
    if not lengths:
        return 0
    median = percentile_nearest_rank([float(item) for item in lengths], 0.50)
    rounded = int(ceil(median / OVERLAP_ROUNDING) * OVERLAP_ROUNDING)
    cap = int(chunk_size * OVERLAP_CAP_RATIO)
    capped = min(rounded, cap - cap % OVERLAP_ROUNDING)
    return max(capped, 0)


def build_configurations(html: str) -> list[ChunkConfiguration]:
    """The derived C50/C75/C90 sizes, each at overlap O0 and O1."""
    sections = extract_logical_sections(html)
    sizes = candidate_sizes(section_lengths(sections))
    paragraphs = paragraph_lengths(sections)

    # Each derived size cap is compared at both overlap conditions, so at most
    # three sizes give at most six configurations.
    ordered: list[ChunkConfiguration] = []
    seen: set[str] = set()
    for size in sizes:
        for overlap in (BASELINE_OVERLAP, candidate_overlap(paragraphs, size)):
            if overlap >= size:
                continue
            candidate = configuration(size, overlap)
            if candidate.config_id in seen:
                continue
            seen.add(candidate.config_id)
            ordered.append(candidate)
    return ordered[:MAX_CONFIGURATIONS]


def measure_configuration(
    normalized: str, config: ChunkConfiguration, model_revision: str = ""
) -> dict:
    """Counts and sizes only. No chunk text is returned."""
    chunks = chunk_text(normalized, config.chunk_size, config.chunk_overlap)
    sizes = [len(chunk.content) for chunk in chunks]
    total = sum(sizes)
    baseline = chunk_text(normalized, config.chunk_size, BASELINE_OVERLAP)
    duplicated = total - sum(len(chunk.content) for chunk in baseline)
    return {
        "config_id": config.config_id,
        "chunk_size": config.chunk_size,
        "chunk_overlap": config.chunk_overlap,
        "chunk_count": len(chunks),
        "embedding_count": len(chunks),
        "character_total": total,
        "character_min": min(sizes) if sizes else 0,
        "character_max": max(sizes) if sizes else 0,
        "character_median": (
            percentile_nearest_rank([float(item) for item in sizes], 0.50) if sizes else 0
        ),
        "source_characters": len(normalized),
        "overlap_duplicated_characters": max(duplicated, 0),
        "model_id": FIXED_MODEL_ID,
        "model_revision": model_revision,
        "dimensions": FIXED_DIMENSIONS,
    }


def extrapolate_capacity(measurement: dict) -> dict:
    """Project to 1,000 articles of 16,000 characters (PoC Plan Phase 2 step 4)."""
    measured_characters = measurement["source_characters"]
    return {
        "config_id": measurement["config_id"],
        "reference_articles": CAPACITY_ARTICLES,
        "reference_characters_per_article": CAPACITY_CHARACTERS,
        "measured_characters": measured_characters,
        "exceeds_reference_length": measured_characters > CAPACITY_CHARACTERS,
        "projected_chunk_count": measurement["chunk_count"] * CAPACITY_ARTICLES,
        "projected_vector_bytes": (
            measurement["embedding_count"]
            * CAPACITY_ARTICLES
            * FIXED_DIMENSIONS
            * VECTOR_BYTES_PER_DIMENSION
        ),
        "projected_chunk_characters": measurement["character_total"] * CAPACITY_ARTICLES,
    }


def load_tuning_dataset(path: Path) -> list[dict]:
    """Phase 2 may only open the tuning set; the acceptance set stays closed."""
    dataset = json.loads(Path(path).read_text(encoding="utf-8"))
    if dataset.get("dataset_kind") != PHASE2_DATASET_KIND:
        raise ValueError(
            f"Phase 2 requires dataset_kind={PHASE2_DATASET_KIND}; "
            "the acceptance set must not be opened before Phase 3"
        )
    return validate_dataset(dataset, expected_kind=PHASE2_DATASET_KIND)
