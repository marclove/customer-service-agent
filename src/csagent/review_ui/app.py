import os
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from csagent.config import aws_client
from csagent.deps import Deps
from csagent.ingress.parser import parse_email
from csagent.workflow.durable import resume_case
from csagent.workflow.orchestrator import process_decision

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def create_app(deps: Deps | None = None) -> FastAPI:
    deps = deps or Deps.default()
    if os.environ.get("CSAGENT_TRACING") == "1":
        from csagent.observability.tracing import configure
        configure()
    app = FastAPI(title="Aurelia Home — Review Console")

    @app.get("/")
    def queue(request: Request):
        items = deps.reviews.list_pending()
        cases = {i.case_id: deps.cases.get(i.case_id) for i in items}
        return TEMPLATES.TemplateResponse(request, "queue.html", {"items": items, "cases": cases})

    @app.get("/case/{case_id}")
    def detail(request: Request, case_id: str):
        case = deps.cases.get(case_id)
        item = deps.reviews.get(case_id)
        raw = aws_client("s3", deps.cfg).get_object(
            Bucket=deps.cfg.inbound_bucket, Key=case.raw_email_ref)["Body"].read()
        email = parse_email(raw)
        return TEMPLATES.TemplateResponse(
            request, "detail.html", {"case": case, "item": item, "email": email})

    @app.get("/history")
    def history(request: Request):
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


app = create_app()
