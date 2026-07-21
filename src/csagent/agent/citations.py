"""Extracts the citation markers a drafted reply actually uses from the
full set of evidence gathered during an agent turn (F3, F4)."""

import re

from csagent.models import Citation


def extract_citations(draft: str, evidence: list[Citation]) -> list[Citation]:
    """Evidence entries whose markers appear in the draft, ordered by first
    appearance. Unknown markers (model hallucinated a number) are dropped —
    the citations_present rule (F3, F4) and groundedness judge catch that."""
    by_marker = {c.marker: c for c in evidence}
    seen: list[Citation] = []
    for m in re.findall(r"\[\d+\]", draft):
        c = by_marker.get(m)
        if c is not None and c not in seen:
            seen.append(c)
    return seen
