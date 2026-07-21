"""review_ui.app (F7): the review console's FastAPI app — reviewer-facing routes
for the pending-review queue, a case's detail/decision view, and closed-case
history, plus the decision endpoint that resolves a case's human-review wait.
Runs against the same ``Deps`` as the ingress CLI and workflow so it reads/writes
the exact stores the durable pipeline uses."""

import os
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from csagent.config import aws_client
from csagent.deps import Deps
from csagent.ingress.parser import parse_email
from csagent.review_ui import presenters
from csagent.workflow.durable import resume_case
from csagent.workflow.orchestrator import process_decision

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
TEMPLATES.env.filters["risk_level"] = presenters.risk_level
TEMPLATES.env.filters["guardrail_summary"] = presenters.guardrail_summary
TEMPLATES.env.filters["edit_distance"] = presenters.format_edit_distance
TEMPLATES.env.filters["tool_args"] = presenters.format_tool_args
TEMPLATES.env.filters["reltime"] = presenters.format_relative_time


def create_app(deps: Deps | None = None) -> FastAPI:
    """Build the review console FastAPI app, closing its routes over `deps`
    (defaulting to the real LocalStack-backed `Deps.default()`) so each route
    handler can be a plain nested function rather than threading deps through
    FastAPI's dependency-injection system. Also opts into OTel tracing (F11)
    when ``CSAGENT_TRACING=1`` is set — this is the only place in the codebase
    that calls ``tracing.configure()``; the workflow/agent modules only ever
    emit spans into a tracer that's already been configured, they never
    configure it themselves."""
    deps = deps or Deps.default()
    if os.environ.get("CSAGENT_TRACING") == "1":
        from csagent.observability.tracing import configure
        configure()
    app = FastAPI(title="Aurelia Home — Review Console")
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

    @app.get("/")
    def queue(request: Request):
        """Reviewer landing page (F7): every ReviewItem still awaiting a
        decision, joined with its parent Case for display context."""
        items = deps.reviews.list_pending()
        cases = {i.case_id: deps.cases.get(i.case_id) for i in items}
        return TEMPLATES.TemplateResponse(request, "queue.html", {"items": items, "cases": cases})

    @app.get("/case/{case_id}")
    def detail(request: Request, case_id: str):
        """Single-case review view (F7): the draft, its citations/guardrail
        report/tool trace, and the decision form, alongside the original
        inbound email re-fetched and re-parsed from S3 so the reviewer sees
        exactly what the customer sent."""
        case = deps.cases.get(case_id)
        item = deps.reviews.get(case_id)
        raw = aws_client("s3", deps.cfg).get_object(
            Bucket=deps.cfg.inbound_bucket, Key=case.raw_email_ref)["Body"].read()
        email = parse_email(raw)
        return TEMPLATES.TemplateResponse(
            request, "detail.html", {"case": case, "item": item, "email": email})

    @app.get("/history")
    def history(request: Request):
        """Closed-case audit log: every terminal Case (closed/manual) with its
        final ReviewItem and, for cases that were actually sent, the archived
        outbound body fetched back from the egress S3 archive (F9) so the
        reviewer can see the exact text the customer received."""
        import json as _json
        rows = []
        for case in deps.cases.list_terminal():
            item = deps.reviews.get(case.case_id)
            sent_body = None
            if case.outbound_ref:
                obj = aws_client("s3", deps.cfg).get_object(
                    Bucket=deps.cfg.outbound_bucket, Key=case.outbound_ref)
                sent_body = _json.loads(obj["Body"].read())["body"]
            rows.append({"case": case, "item": item, "sent_body": sent_body})
        return TEMPLATES.TemplateResponse(request, "history.html", {"rows": rows})

    @app.post("/case/{case_id}/decision")
    async def decide(case_id: str, decision: str = Form(...), edited_body: str = Form(""),
                     notes: str = Form(""), callback_token: str = Form(...)):
        """Submit handler for the reviewer's approve/edit/reject decision
        (F7, F8, F9). ``callback_token`` is the hidden form field carrying the
        ReviewItem's opaque token, checked against ``ReviewItem.callback_token``.

        Branches on whether the case is running under the durable workflow
        (F10): a durable case's decide step is the workflow's own
        ``wait_for_callback`` resolution, so this route calls ``resume_case``
        (the local analogue of SendTaskSuccess) and must NOT also invoke
        ``process_decision`` directly — that would run the decision pipeline
        twice. Before resuming, this route itself checks the case status and
        token so a stale or already-decided durable case's resubmitted form is
        a no-op. A non-durable case (eval harness / interactive demo, no
        ``durable_arn``) has no workflow to resume, so this route drives
        ``process_decision`` itself directly — that path has no equivalent
        no-op guard, so a mismatched token raises (``process_decision`` itself
        rejects it) rather than being silently ignored."""
        case = deps.cases.get(case_id)
        if case is not None and case.durable_arn:
            # Durable case: resolve the workflow's wait_for_callback (the local
            # analogue of a SendTaskSuccess call). The workflow's decide step runs
            # process_decision itself, so we must NOT also call it here.
            item = deps.reviews.get(case_id)
            stale = item is None or item.callback_token != callback_token
            if case.status in ("pending_review", "redrafting") and not stale:
                await resume_case(
                    case_id,
                    {"decision": decision, "edited_body": edited_body or None,
                     "notes": notes or None},
                    deps,
                )
            # else: already decided or a stale form token -> idempotent no-op.
        else:
            # Non-durable path (eval harness / interactive orchestrator demo).
            await process_decision(case_id, decision, deps,
                                   edited_body=edited_body or None, notes=notes or None,
                                   callback_token=callback_token)
        return RedirectResponse("/", status_code=303)

    return app


# Module-level singleton: the app served by ``uvicorn csagent.review_ui.app:app``,
# built with default (real) Deps.
app = create_app()
