"""Workflow package: the durable, per-case lifecycle definition (PRD §4) —
ingest, agent turn, queue, wait-for-decision, send. `orchestrator` holds the
actual step logic and the two pipelines that stitch it together;
`durable.py` wraps those same steps as durable-execution activities/workflow
(F10); `ingestion.py` is the pre-workflow entry point that idempotently
creates the Case and starts the durable execution (I1).
"""
