"""Observability: minimal JSONL metrics sink (F11). Appends one row per
case-level event (queued/decided) so outcomes are queryable offline without
standing up an OTel collector."""

import json
from pathlib import Path

from csagent.config import Config
from csagent.models import now_iso


def record_case_metrics(case_id: str, event: str, cfg: Config | None = None, **fields) -> None:
    """Append one JSONL row to ``cfg.metrics_path``: ``{case_id, event, ts, **fields}``.

    Lightweight, dependency-free metrics sink (no OTel/collector required) so
    case-level outcomes (queued/decided) are queryable offline."""
    cfg = cfg or Config()
    path = Path(cfg.metrics_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"case_id": case_id, "event": event, "ts": now_iso(), **fields}) + "\n")
