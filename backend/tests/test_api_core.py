from concurrent.futures import ThreadPoolExecutor

from app.core.auth import provision

BASE = "/api/v1"
TASKS = BASE + "/prompt-tasks"
P = TASKS + "/p"


def test_health(client):
    assert client.get(BASE + "/health").json() == {"status": "ok"}
    for path in [
        "/docs",
        "/openapi.json",
        BASE + "/system/host",
        BASE + "/jobs",
        BASE + "/jobs/j",
        P,
    ]:
        assert client.get(path).status_code == 200
    assert client.get(BASE + "/jobs/missing").status_code == 404


def test_claim_race(client):
    with ThreadPoolExecutor(2) as pool:
        assert sorted(
            pool.map(lambda _: client.post(P + "/claim").status_code, range(2))
        ) == [200, 409]
    with client.app.state.db.write() as db:
        db.execute("UPDATE prompt_task SET lease_expires_at=0")
    assert client.get(TASKS).json()
    assert client.post(P + "/claim").status_code == 200


def test_submit(client):
    assert client.get(TASKS + "?status=open").json()[0]["id"] == "p"
    headers = {"Idempotency-Key": "claim"}
    grant = client.post(P + "/claim", headers=headers).json()
    assert client.post(P + "/claim", headers=headers).json() == grant
    assert not client.get(TASKS).json()
    assert "lease_token" not in client.get(P).json()
    assert client.post(P + "/heartbeat", json={"lease_token": "bad"}).status_code == 409
    assert client.post(
        P + "/heartbeat", json={"lease_token": grant["lease_token"]}
    ).json()["expires_at"] >= grant.pop("expires_at")
    body = dict(
        grant, source="h3-prompt-writing", prompt="test", skill_version="2026-11"
    )
    assert client.put(P, json=body).status_code == 422

    def put(**changes):
        return client.put(P, json=body | changes, headers={"Idempotency-Key": "submit"})

    assert put(signature="bad").status_code == 422
    assert put(source="other").status_code == 422
    stale = put(expected_version=2)
    assert stale.status_code == 409 and stale.json()["code"] == "stale_version"
    result = put()
    assert result.status_code == 200 and result.json()["expected_version"] == 2
    assert put().json() == result.json()
    assert put(prompt="changed").json()["code"] == "idempotency_conflict"
    sse = client.get(BASE + "/events?since=1")
    assert sse.headers["content-type"].startswith("text/event-stream")
    assert "id: 1" not in sse.text and "id: 2" in sse.text and "id: 3" in sse.text
    assert (
        "id:" not in client.get(BASE + "/events", headers={"Last-Event-ID": "3"}).text
    )


def test_auth(client):
    client.headers.pop("authorization")
    assert client.get(P).status_code == 401

    def login(scopes, **kwargs):
        with client.app.state.db.write() as db:
            provision(
                db,
                "test",
                scopes,
                lambda t: client.headers.update({"Authorization": "Bearer " + t}),
                **kwargs,
            )

    login(["read"])
    assert client.get(P).status_code == 403
    login(["produce", "read"], series=["b"])
    assert client.get(P).status_code == 403
    assert client.get(TASKS).json() == client.get(BASE + "/jobs").json() == []
    login(["produce"], rate_limit=0)
    assert client.get(P).status_code == 429
    login(["produce"], daily_write_limit=0)
    assert client.post(P + "/claim").status_code == 429


def test_expired_lease(client):
    grant = client.post(P + "/claim").json()
    with client.app.state.db.write() as db:
        db.execute("UPDATE prompt_task SET lease_expires_at=0")
    expired = client.post(P + "/heartbeat", json={"lease_token": grant["lease_token"]})
    assert expired.status_code == 409 and expired.json()["code"] == "lease_expired"
    assert expired.headers["X-Request-ID"] == expired.json()["request_id"]
    assert client.post(P + "/claim").json()["nonce"] != grant["nonce"]
