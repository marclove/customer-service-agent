"""KB corpus chunking (F3 Grounding): splits an authored markdown doc into
sized passages before embedding, so citations can point at a specific chunk
rather than a whole document."""


def chunk_markdown(doc_id: str, title: str, text: str, max_chars: int = 1200) -> list[dict]:
    """Greedy paragraph accumulation: split on blank lines, pack paragraphs
    into chunks of at most max_chars. The H1 title line is dropped (title
    travels as metadata)."""
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip() and not p.strip().startswith("# ")]
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        candidate = f"{current}\n\n{para}".strip() if current else para
        if current and len(candidate) > max_chars:
            chunks.append(current)
            current = para
        else:
            current = candidate
    if current:
        chunks.append(current)
    return [
        {"chunk_id": f"{doc_id}#{i}", "doc_id": doc_id, "title": title, "text": chunk}
        for i, chunk in enumerate(chunks)
    ]
