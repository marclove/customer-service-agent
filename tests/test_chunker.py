from pathlib import Path

from csagent.retrieval.chunker import chunk_markdown


def test_chunks_have_ids_and_metadata():
    text = Path("corpus/delivery-timeframes.md").read_text()
    chunks = chunk_markdown("delivery-timeframes", "Delivery Timeframes", text)
    assert chunks[0]["chunk_id"] == "delivery-timeframes#0"
    assert all(c["doc_id"] == "delivery-timeframes" for c in chunks)
    assert any("5–8 business days" in c["text"] for c in chunks)


def test_long_docs_split_below_max_chars():
    text = "# T\n\n" + "\n\n".join(f"Paragraph {i}. " + "x" * 300 for i in range(10))
    chunks = chunk_markdown("t", "T", text, max_chars=700)
    assert len(chunks) > 1
    assert all(len(c["text"]) <= 700 for c in chunks)
