import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from test_delivery_support import (
    BASE,
    EP,
    SERIES,
    create_approved_cut,
    create_cut,
    make_delivery_client,
    provision_token,
)

from app.delivery import include_delivery_router


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def test_401_without_token_everywhere(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    dclient.headers.pop("authorization", None)
    requests = [
        ("GET", f"{BASE}/episodes/{EP}/cuts", None),
        ("POST", f"{BASE}/episodes/{EP}/cuts", {"render_ids": ["r1"]}),
        ("PATCH", f"{BASE}/cuts/{cut['id']}", {"expected_version": cut["version"]}),
        ("POST", f"{BASE}/cuts/{cut['id']}/approve", {"expected_version": cut["version"]}),
        ("POST", f"{BASE}/cuts/{cut['id']}/impact", {"change_type": "render", "id": "r1"}),
        ("GET", f"{BASE}/episodes/{EP}/tracks", None),
        ("PATCH", f"{BASE}/episodes/{EP}/tracks", {"expected_version": 1, "tracks": []}),
        ("POST", f"{BASE}/episodes/{EP}/assemble", {}),
        ("POST", f"{BASE}/episodes/{EP}/subtitles", {}),
        ("POST", f"{BASE}/episodes/{EP}/dialogue-check", {"transcript": []}),
        ("POST", f"{BASE}/episodes/{EP}/deliver", {}),
        ("GET", f"{BASE}/episodes/{EP}/resolve-export?format=fcpxml", None),
        ("GET", f"{BASE}/episodes/{EP}/audit-report", None),
        ("GET", f"{BASE}/episodes/{EP}/artifacts", None),
    ]
    for method, url, payload in requests:
        response = dclient.request(method, url, json=payload)
        assert response.status_code == 401, (method, url, response.text)
    dclient.headers.update({"Authorization": "Bearer not-a-real-token"})
    assert dclient.get(f"{BASE}/episodes/{EP}/cuts").status_code == 401


def test_403_scope_matrix(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    draft = create_cut(dclient, ("r1",))

    provision_token(dclient, ["read"], series=[SERIES])
    assert dclient.get(f"{BASE}/episodes/{EP}/cuts").status_code == 200
    assert dclient.get(f"{BASE}/episodes/{EP}/tracks").status_code == 200
    assert dclient.get(f"{BASE}/episodes/{EP}/artifacts").status_code == 200
    assert dclient.get(f"{BASE}/episodes/{EP}/audit-report").status_code == 200
    assert dclient.get(
        f"{BASE}/episodes/{EP}/resolve-export?format=fcpxml"
    ).status_code in (200, 409)
    assert dclient.post(
        f"{BASE}/cuts/{cut['id']}/impact",
        json={"change_type": "render", "id": "r1"},
    ).status_code == 200
    assert dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={"transcript": [{"start_sec": 0, "end_sec": 1, "text": "x"}]},
    ).status_code == 200
    # Writes are forbidden for read-only tokens.
    for method, url, payload in [
        ("POST", f"{BASE}/episodes/{EP}/cuts", {"render_ids": ["r1"]}),
        ("PATCH", f"{BASE}/cuts/{cut['id']}", {"expected_version": 99}),
        ("POST", f"{BASE}/cuts/{cut['id']}/approve", {"expected_version": 99}),
        ("PATCH", f"{BASE}/episodes/{EP}/tracks", {"expected_version": 99, "tracks": []}),
        ("POST", f"{BASE}/episodes/{EP}/assemble", {}),
        ("POST", f"{BASE}/episodes/{EP}/subtitles", {}),
        ("POST", f"{BASE}/episodes/{EP}/deliver", {}),
    ]:
        response = dclient.request(method, url, json=payload)
        assert response.status_code == 403, (method, url, response.text)

    # Review-only token can approve a cut, but not produce other artifacts.
    provision_token(dclient, ["review"], series=[SERIES])
    approved = dclient.post(
        f"{BASE}/cuts/{draft['id']}/approve",
        json={"expected_version": draft["version"]},
    )
    assert approved.status_code == 200
    assert dclient.post(
        f"{BASE}/episodes/{EP}/cuts", json={"render_ids": ["r1"]}
    ).status_code == 403
    assert dclient.post(
        f"{BASE}/episodes/{EP}/assemble", json={}
    ).status_code == 403
    assert dclient.post(
        f"{BASE}/episodes/{EP}/subtitles", json={}
    ).status_code == 403
    assert dclient.post(
        f"{BASE}/episodes/{EP}/deliver", json={}
    ).status_code == 403
    assert dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={"transcript": [{"start_sec": 0, "end_sec": 1, "text": "x"}]},
    ).status_code == 403

    # Series scope is enforced on every route.
    provision_token(dclient, ["read", "produce", "review"], series=["other-series"])
    assert dclient.get(f"{BASE}/episodes/{EP}/cuts").status_code == 403
    assert dclient.get(f"{BASE}/episodes/{EP}/tracks").status_code == 403
    assert dclient.post(
        f"{BASE}/episodes/{EP}/cuts", json={"render_ids": ["r1"]}
    ).status_code == 403
    assert dclient.patch(
        f"{BASE}/cuts/{cut['id']}",
        json={"expected_version": cut["version"]},
    ).status_code == 403
    assert dclient.post(
        f"{BASE}/cuts/{cut['id']}/impact",
        json={"change_type": "render", "id": "r1"},
    ).status_code == 403
    assert dclient.post(f"{BASE}/episodes/{EP}/deliver", json={}).status_code == 403


def test_404_and_422_matrix(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    requests_404 = [
        ("GET", f"{BASE}/episodes/NOPE/cuts", None),
        ("POST", f"{BASE}/episodes/NOPE/cuts", {"render_ids": ["r1"]}),
        ("GET", f"{BASE}/episodes/NOPE/tracks", None),
        ("PATCH", f"{BASE}/episodes/NOPE/tracks", {"expected_version": 1, "tracks": []}),
        ("POST", f"{BASE}/episodes/NOPE/assemble", {}),
        ("POST", f"{BASE}/episodes/NOPE/subtitles", {}),
        ("POST", f"{BASE}/episodes/NOPE/dialogue-check", {"transcript": []}),
        ("POST", f"{BASE}/episodes/NOPE/deliver", {}),
        ("GET", f"{BASE}/episodes/NOPE/resolve-export?format=fcpxml", None),
        ("GET", f"{BASE}/episodes/NOPE/audit-report", None),
        ("GET", f"{BASE}/episodes/NOPE/artifacts", None),
        ("PATCH", f"{BASE}/cuts/nope", {"expected_version": 1}),
        ("POST", f"{BASE}/cuts/nope/approve", {"expected_version": 1}),
        ("POST", f"{BASE}/cuts/nope/impact", {"change_type": "render", "id": "r1"}),
        ("GET", f"{BASE}/episodes/{EP}/artifacts/nope", None),
        ("GET", f"{BASE}/episodes/{EP}/artifacts/nope/content", None),
    ]
    for method, url, payload in requests_404:
        response = dclient.request(method, url, json=payload)
        assert response.status_code == 404, (method, url, response.text)
    assert dclient.patch(
        f"{BASE}/cuts/{cut['id']}", json={"note": "no expected_version"}
    ).status_code == 422
    assert dclient.post(
        f"{BASE}/cuts/{cut['id']}/approve", json={}
    ).status_code == 422
    assert dclient.post(
        f"{BASE}/cuts/{cut['id']}/impact", json={"change_type": "nope", "id": "r1"}
    ).status_code == 422
    assert dclient.post(
        f"{BASE}/cuts/{cut['id']}/impact", json={"change_type": "render"}
    ).status_code == 422
    assert dclient.post(
        f"{BASE}/episodes/{EP}/subtitles", json={"beats": "not-a-list"}
    ).status_code == 422
    assert dclient.patch(
        f"{BASE}/episodes/{EP}/tracks",
        json={"expected_version": 1, "tracks": [{"type": "music"}]},
    ).status_code == 422


def test_rate_limit_and_daily_write_limit(dclient):
    provision_token(
        dclient, ["read"], series=[SERIES], rate_limit=0, daily_write_limit=1000
    )
    limited = dclient.get(f"{BASE}/episodes/{EP}/cuts")
    assert limited.status_code == 429
    assert limited.json()["code"] == "rate_limited"
    provision_token(
        dclient, ["produce"], series=[SERIES], rate_limit=1000, daily_write_limit=0
    )
    blocked = dclient.post(
        f"{BASE}/episodes/{EP}/cuts", json={"render_ids": ["r1"]}
    )
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "rate_limited"


def test_include_delivery_router_does_not_clobber_existing_audit_route():
    # Test the conditional mount in isolation: any app that already owns
    # GET /episodes/{ep}/audit-report (for example the reviews router mounted
    # by create_app in the integrated app) keeps that route.
    app = FastAPI()
    dummy = APIRouter(prefix="/api/v1")

    @dummy.get("/episodes/{ep}/audit-report")
    def existing_audit(ep: str):
        return {"source": "reviews", "episode_id": ep}

    app.include_router(dummy)
    include_delivery_router(app)
    with TestClient(app) as client:
        response = client.get(f"{BASE}/episodes/{EP}/audit-report")
        assert response.status_code == 200
        assert response.json() == {"source": "reviews", "episode_id": EP}
        spec_paths = client.get("/openapi.json").json()["paths"]
    assert "get" in spec_paths["/api/v1/episodes/{ep}/audit-report"]
    # Delivery routes are still mounted even when its audit route is skipped.
    assert "/api/v1/episodes/{ep}/cuts" in spec_paths
