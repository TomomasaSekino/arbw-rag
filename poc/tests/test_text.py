from arbw_poc.text import chunk_text, extract_logical_blocks, normalize_html


def test_normalize_html_removes_active_content() -> None:
    result = normalize_html("<h2>Title</h2><script>secret()</script><p>Body&nbsp;text</p>")
    assert result == "Title\n\nBody text"
    assert extract_logical_blocks("<h2>Title</h2><p>Body&nbsp;text</p>") == [
        "Title",
        "Body text",
    ]


def test_chunk_text_preserves_all_text_without_overlap() -> None:
    text = "First paragraph.\n\nSecond paragraph."
    chunks = chunk_text(text, max_characters=20, overlap=0)
    assert [chunk.content for chunk in chunks] == ["First paragraph.", "Second paragraph."]
    assert [chunk.index for chunk in chunks] == [0, 1]


def test_chunk_text_splits_long_paragraph_with_overlap() -> None:
    chunks = chunk_text("abcdefghij", max_characters=6, overlap=2)
    assert [chunk.content for chunk in chunks] == ["abcdef", "efghij"]
