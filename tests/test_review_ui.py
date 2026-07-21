import pytest
from fastapi.testclient import TestClient

from csagent.review_ui.app import create_app
from tests.test_review_queue import deps, legit, queue_one

pytestmark = pytest.mark.localstack


@pytest.fixture
def client(deps):
    return TestClient(create_app(deps)), deps


async def test_queue_empty_state(client):
    tc, deps = client
    deps.reviews.list_pending = lambda: []   # force an empty queue without touching the shared store
    page = tc.get("/").text
    assert "Queue is clear" in page


async def test_queue_shows_risk_and_triage(client):
    tc, deps = client
    await queue_one(deps)
    page = tc.get("/").text
    assert "badge-" in page      # a risk badge rendered
    assert "legit" in page       # triage chip category


async def test_queue_lists_pending_with_flags(client):
    tc, deps = client
    case, _ = await queue_one(deps)
    page = tc.get("/").text
    assert case.case_id in page
    assert "Where is my order O-1001?" in page


async def test_detail_shows_three_panes(client):
    tc, deps = client
    case, result = await queue_one(deps)
    page = tc.get(f"/case/{case.case_id}").text
    assert "hasn" in page and "arrived" in page  # original email pane (email body auto-escaped)
    assert "Denver" in page                    # draft pane
    assert "groundedness" in page              # guardrail report pane
    assert "lookup_order" in page              # tool trace


async def test_detail_shows_source_badges_and_meta(client):
    tc, deps = client
    case, _ = await queue_one(deps)
    page = tc.get(f"/case/{case.case_id}").text
    assert "badge-tool" in page or "badge-kb" in page   # citation source badge
    assert "order_id=O-1001" in page                    # formatted tool args
    assert "pending_review" in page                     # status in meta row


async def test_detail_decision_form_has_reveal_and_diff_hooks(client):
    tc, deps = client
    case, _ = await queue_one(deps)
    page = tc.get(f"/case/{case.case_id}").text
    assert 'data-field="edit"' in page
    assert 'data-field="reject"' in page
    assert "data-draft=" in page
    assert "/static/decision.js" in page


async def test_post_decision_approves_and_redirects(client):
    tc, deps = client
    case, _ = await queue_one(deps)
    item = deps.reviews.get(case.case_id)
    resp = tc.post(f"/case/{case.case_id}/decision",
                   data={"decision": "approve", "edited_body": "", "notes": "",
                         "callback_token": item.callback_token},
                   follow_redirects=False)
    assert resp.status_code == 303
    assert deps.cases.get(case.case_id).status == "closed"


async def test_history_shows_closed_case_with_sent_body(client):
    tc, deps = client
    case, result = await queue_one(deps)
    from csagent.workflow.orchestrator import process_decision
    await process_decision(case.case_id, "approve", deps)
    page = tc.get("/history").text
    assert case.case_id in page
    assert "closed" in page
    assert "Denver" in page          # sent body rendered


def test_static_assets_served(client):
    tc, _ = client
    resp = tc.get("/static/pico.min.css")
    assert resp.status_code == 200
    assert len(resp.text) > 1000


def test_diff_and_decision_scripts_served(client):
    tc, _ = client
    assert tc.get("/static/diff.js").status_code == 200
    assert "csRenderDiff" in tc.get("/static/diff.js").text
    assert tc.get("/static/decision.js").status_code == 200


async def test_history_empty_state(client):
    tc, deps = client
    deps.cases.list_terminal = lambda: []   # force empty history without touching the shared store
    page = tc.get("/history").text
    assert "No closed cases yet" in page


async def test_history_shows_edit_distance_percent(client):
    tc, deps = client
    case, _ = await queue_one(deps)
    from csagent.workflow.orchestrator import process_decision
    await process_decision(case.case_id, "edit", deps,
                           edited_body="A completely different reply body." + " pad" * 20)
    page = tc.get("/history").text
    assert "edit distance" in page
    assert "%" in page
