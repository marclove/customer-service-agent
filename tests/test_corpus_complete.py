from pathlib import Path

EXPECTED = {
    "shipping-methods", "delivery-timeframes", "order-tracking", "missing-delivery",
    "product-care-faq", "contact-hours",
    "returns-policy", "refund-policy", "warranty", "damaged-items", "tone-guide",
}


def test_all_corpus_docs_present_and_titled():
    found = {p.stem for p in Path("corpus").glob("*.md")}
    assert EXPECTED <= found
    for p in Path("corpus").glob("*.md"):
        assert p.read_text().startswith("# "), f"{p} missing H1 title"
