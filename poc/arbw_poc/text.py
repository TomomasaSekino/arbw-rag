from dataclasses import dataclass
from hashlib import sha256
import re
import unicodedata

from bs4 import BeautifulSoup


@dataclass(frozen=True)
class Chunk:
    index: int
    start_offset: int
    end_offset: int
    content: str
    content_hash: str


HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6")
BLOCK_TAGS = (*HEADING_TAGS, "p", "li", "pre", "blockquote")


def block_text(element) -> str:
    text = unicodedata.normalize("NFKC", element.get_text(" ", strip=True))
    return re.sub(r"[\t\r\f\v ]+", " ", text).strip()


def extract_logical_blocks(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    for element in soup(["script", "style", "noscript"]):
        element.decompose()
    blocks = []
    for element in soup.find_all(list(BLOCK_TAGS)):
        text = block_text(element)
        if text:
            blocks.append(text)
    return blocks


def normalize_html(html: str) -> str:
    return "\n\n".join(extract_logical_blocks(html))


def chunk_text(text: str, max_characters: int, overlap: int = 0) -> list[Chunk]:
    if max_characters <= 0 or overlap < 0 or overlap >= max_characters:
        raise ValueError("invalid chunk settings")
    if not text:
        return []

    paragraphs = [paragraph.strip() for paragraph in text.split("\n\n") if paragraph.strip()]
    chunks: list[Chunk] = []
    cursor = 0
    buffer = ""
    buffer_start = 0

    def append_buffer(value: str, start: int) -> None:
        if not value:
            return
        index = len(chunks)
        chunks.append(
            Chunk(index, start, start + len(value), value, sha256(value.encode("utf-8")).hexdigest())
        )

    for paragraph in paragraphs:
        paragraph_start = text.find(paragraph, cursor)
        cursor = paragraph_start + len(paragraph)
        if len(paragraph) > max_characters:
            append_buffer(buffer, buffer_start)
            buffer = ""
            step = max_characters - overlap
            for position in range(0, len(paragraph), step):
                piece = paragraph[position : position + max_characters]
                append_buffer(piece, paragraph_start + position)
                if position + max_characters >= len(paragraph):
                    break
            continue

        candidate = paragraph if not buffer else f"{buffer}\n\n{paragraph}"
        if len(candidate) <= max_characters:
            if not buffer:
                buffer_start = paragraph_start
            buffer = candidate
        else:
            append_buffer(buffer, buffer_start)
            carry = buffer[-overlap:] if overlap else ""
            buffer = f"{carry}\n\n{paragraph}" if carry else paragraph
            buffer_start = max(paragraph_start - len(carry) - (2 if carry else 0), 0)

    append_buffer(buffer, buffer_start)
    return chunks
