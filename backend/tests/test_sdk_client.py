"""Unit tests for the stdlib-only ``tela_studio`` Python SDK.

All HTTP traffic goes through an injected fake transport: no sockets, no
real waits (sleep/clock are injected), no backend process required.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from tela_studio import (
    DEFAULT_BASE_URL,
    ApiError,
    Client,
    Page,
    TelaStudioError,
    TransportError,
    TransportSendError,
    WaitTimeoutError,
    normalize_base_url,
)
from tela_studio.transport import HttpResponse, normalize_headers

TOKEN = "secret-token-abc123"


def response(data=None, *, status=200, headers=None, raw=None):
    if raw is not None:
        body = raw
    elif data is None:
        body = b""
    else:
        body = json.dumps(data).encode("utf-8")
    merged = {"content-type": "application/json"}
    merged.update(headers or {})
    return HttpResponse(status, normalize_headers(merged), body)


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def send(self, method, url, headers, body, timeout):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
            }
        )
        if not self.responses:
            raise AssertionError(f"unexpected request: {method} {url}")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_client(responses, **kwargs):
    transport = FakeTransport(responses)
    sleeps = []
    client = Client(
        "http://studio.test/api/v1",
        TOKEN,
        transport=transport,
        sleep=sleeps.append,
        **kwargs,
    )
    return client, transport, sleeps


def query(call):
    return parse_qs(urlsplit(call["url"]).query)


def body_json(call):
    assert call["body"] is not None
    return json.loads(call["body"].decode("utf-8"))


# --------------------------------------------------------------------- config


def test_base_url_normalization_and_validation():
    assert normalize_base_url("http://127.0.0.1:8000") == "http://127.0.0.1:8000/api/v1"
    assert normalize_base_url("http://127.0.0.1:8000/") == "http://127.0.0.1:8000/api/v1"
    assert (
        normalize_base_url("http://127.0.0.1:8000/api/v1/")
        == "http://127.0.0.1:8000/api/v1"
    )
    assert (
        normalize_base_url("https://studio.example/custom?x=1#frag")
        == "https://studio.example/custom"
    )
    assert normalize_base_url(None) == DEFAULT_BASE_URL
    with pytest.raises(ValueError):
        normalize_base_url("ftp://studio.test")
    with pytest.raises(ValueError):
        normalize_base_url("not-a-url")
    with pytest.raises(ValueError):
        Client("http://studio.test", TOKEN, timeout=0)
    with pytest.raises(ValueError):
        Client("http://studio.test", TOKEN, retries=-1)
    with pytest.raises(ValueError):
        Client("http://studio.test", TOKEN, retry_backoff=-0.1)


def test_from_env_reads_url_token_timeout_and_retries(monkeypatch):
    monkeypatch.setenv("TELA_STUDIO_URL", "http://env.test:9000")
    monkeypatch.setenv("TELA_STUDIO_API_URL", "http://ignored.test:8000/api/v1")
    monkeypatch.setenv("TELA_STUDIO_TOKEN", " env-token ")
    monkeypatch.setenv("TELA_STUDIO_TIMEOUT", "4.5")
    monkeypatch.setenv("TELA_STUDIO_RETRIES", "5")
    client = Client.from_env(transport=FakeTransport([]))
    assert client.base_url == "http://env.test:9000/api/v1"
    assert client.has_token is True
    assert client.timeout == 4.5
    assert client.retries == 5
    assert TOKEN not in repr(client)

    override = Client.from_env(
        base_url="http://override.test/api/v1",
        token="other",
        timeout=1.0,
        retries=0,
        transport=FakeTransport([]),
    )
    assert override.base_url == "http://override.test/api/v1"
    assert override.timeout == 1.0
    assert override.retries == 0


def test_from_env_fallbacks_and_invalid_numbers(monkeypatch):
    for name in (
        "TELA_STUDIO_URL",
        "TELA_STUDIO_API_URL",
        "TELA_STUDIO_BASE_URL",
        "TELA_STUDIO_TOKEN",
        "TELA_STUDIO_TIMEOUT",
        "TELA_STUDIO_RETRIES",
    ):
        monkeypatch.delenv(name, raising=False)
    client = Client.from_env(transport=FakeTransport([]))
    assert client.base_url == DEFAULT_BASE_URL
    assert client.has_token is False
    assert client.timeout == 10.0
    assert client.retries == 2

    monkeypatch.setenv("TELA_STUDIO_API_URL", "http://api.test:8000/api/v1")
    monkeypatch.setenv("TELA_STUDIO_TIMEOUT", "nope")
    monkeypatch.setenv("TELA_STUDIO_RETRIES", "-3")
    monkeypatch.setenv("TELA_STUDIO_TOKEN", "   ")
    client = Client.from_env(transport=FakeTransport([]))
    assert client.base_url == "http://api.test:8000/api/v1"
    assert client.has_token is False
    assert client.timeout == 10.0
    assert client.retries == 2

    monkeypatch.delenv("TELA_STUDIO_API_URL")
    monkeypatch.setenv("TELA_STUDIO_BASE_URL", "http://base.test:8000/api/v1")
    assert (
        Client.from_env(transport=FakeTransport([])).base_url
        == "http://base.test:8000/api/v1"
    )


def test_repr_and_errors_never_expose_token():
    client, _transport, _sleeps = make_client([])
    assert TOKEN not in repr(client)
    assert TOKEN not in str(client)
    assert client.has_token is True

    client, transport, _sleeps = make_client(
        [
            response(
                {
                    "code": "stale_version",
                    "message": f"token {TOKEN} leaked",
                    "details": {"current_version": 3, "echo": f"Bearer {TOKEN}"},
                    "request_id": "req-1",
                },
                status=409,
            )
        ]
    )
    with pytest.raises(ApiError) as excinfo:
        client.get_series("s1")
    error = excinfo.value
    assert error.code == "stale_version"
    assert error.status_code == 409
    assert error.request_id == "req-1"
    assert error.details["current_version"] == 3
    assert TOKEN not in error.message
    assert TOKEN not in json.dumps(error.to_dict())
    assert "[REDACTED]" in error.message
    assert error.details["echo"] == "Bearer [REDACTED]"
    assert TOKEN not in repr(error)
    headers = transport.calls[0]["headers"]
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in transport.calls[0]["url"]


def test_request_headers_omit_authorization_without_token():
    transport = FakeTransport([response({"status": "ok"})])
    client = Client("http://studio.test/api/v1", None, transport=transport)
    assert client.has_token is False
    assert client.health() == {"status": "ok"}
    call = transport.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "http://studio.test/api/v1/health"
    assert "Authorization" not in call["headers"]
    assert call["headers"]["Accept"] == "application/json"
    assert call["body"] is None


# ---------------------------------------------------------------- system / ops


def test_status_composes_health_and_host():
    client, transport, _sleeps = make_client(
        [
            response({"status": "ok"}),
            response({"system": "Linux", "machine": "x86_64", "python": "3.12.0"}),
        ]
    )
    data = client.status()
    assert data["health"] == {"status": "ok"}
    assert data["host"]["system"] == "Linux"
    assert [call["url"] for call in transport.calls] == [
        "http://studio.test/api/v1/health",
        "http://studio.test/api/v1/system/host",
    ]


def test_gpu_leases_ops_runs_and_run_detail():
    client, transport, _sleeps = make_client(
        [
            response({"status": "ok", "count": 1, "gpus": [{"index": 0}]}),
            response({"count": 0, "leases": []}),
            response({"count": 1, "runs": [{"run_id": "run_1"}]}),
            response({"run_id": "run_1", "status": "completed"}),
        ]
    )
    assert client.get_gpu()["count"] == 1
    assert client.list_gpu_leases(state="active", job_type="render", active=False, limit=5) == {
        "count": 0,
        "leases": [],
    }
    assert client.list_ops_runs(kind="backup", limit=5)["runs"][0]["run_id"] == "run_1"
    assert client.get_ops_run("run/1")["status"] == "completed"
    assert query(transport.calls[1]) == {
        "state": ["active"],
        "job_type": ["render"],
        "active": ["false"],
        "limit": ["5"],
    }
    assert query(transport.calls[2]) == {"kind": ["backup"], "limit": ["5"]}
    assert transport.calls[3]["url"].endswith("/system/ops/runs/run%2F1")


# ---------------------------------------------------------- series / episodes


def test_series_and_episode_read_write():
    client, transport, _sleeps = make_client(
        [
            response([]),
            response({"id": "s1", "name": "Series"}, status=201),
            response({"id": "s1", "name": "Series"}),
            response([]),
            response({"id": "e1", "series_id": "s1"}, status=201),
            response({"id": "e1", "shots": []}),
        ]
    )
    assert client.list_series() == []
    created = client.create_series(
        "Series",
        id="s1",
        width=1376,
        aspect="16:9",
        characters=["ollie"],
        idempotency_key="key-series",
    )
    assert created["id"] == "s1"
    assert client.get_series("s1")["name"] == "Series"
    assert client.list_episodes("s1") == []
    assert (
        client.create_episode(
            "s1",
            id="e1",
            title="Episode 1",
            target_sentences=["Hello, Ollie!"],
            segment_count=2,
            idempotency_key="key-ep",
        )["id"]
        == "e1"
    )
    assert client.get_episode("e1")["id"] == "e1"

    create_call = transport.calls[1]
    assert create_call["method"] == "POST"
    assert create_call["url"] == "http://studio.test/api/v1/series"
    assert create_call["headers"]["Idempotency-Key"] == "key-series"
    assert create_call["headers"]["Content-Type"] == "application/json"
    assert body_json(create_call) == {
        "name": "Series",
        "id": "s1",
        "width": 1376,
        "aspect": "16:9",
        "characters": ["ollie"],
    }
    episode_call = transport.calls[4]
    assert episode_call["url"] == "http://studio.test/api/v1/series/s1/episodes"
    assert episode_call["headers"]["Idempotency-Key"] == "key-ep"
    assert body_json(episode_call) == {
        "id": "e1",
        "title": "Episode 1",
        "target_sentences": ["Hello, Ollie!"],
        "segment_count": 2,
    }


def test_segment_validation_and_quoting():
    client, transport, _sleeps = make_client([response({"id": "a/b"})])
    assert client.get_series("a/b") == {"id": "a/b"}
    assert transport.calls[0]["url"].endswith("/series/a%2Fb")
    for bad in ("", "   ", None, True):
        with pytest.raises(TelaStudioError) as excinfo:
            client.get_episode(bad)
        assert excinfo.value.code == "invalid_input"
    assert len(transport.calls) == 1


def test_script_get_and_put():
    script = {"target_sentences": ["Hello"], "segments": []}
    client, transport, _sleeps = make_client(
        [
            response({"episode_id": "e1", "version": 0, "script": script}),
            response({"episode_id": "e1", "version": 1, "script": script}),
        ]
    )
    assert client.get_script("e1")["version"] == 0
    written = client.put_script(
        "e1",
        script,
        expected_version=0,
        source="generated",
        idempotency_key="key-script",
    )
    assert written["version"] == 1
    put_call = transport.calls[1]
    assert put_call["method"] == "PUT"
    assert put_call["url"].endswith("/episodes/e1/script")
    assert put_call["headers"]["Idempotency-Key"] == "key-script"
    assert body_json(put_call) == {
        "expected_version": 0,
        "source": "generated",
        "script": script,
    }


# ---------------------------------------------------------------- render / jobs


def test_render_submit_show_cancel_and_optional_body():
    client, transport, _sleeps = make_client(
        [
            response(
                {"job_id": "job_1", "render_id": "r_1", "status": "queued"},
                status=202,
            ),
            response({"id": "r_1", "status": "queued"}),
            response({"id": "job_1", "status": "cancelled"}),
            response({"id": "job_1", "status": "cancelled"}),
        ]
    )
    submitted = client.submit_render(
        "a dog on the beach",
        type="first_frame",
        frames=24,
        fps=24.0,
        engine="mock",
        idempotency_key="key-render",
    )
    assert submitted["job_id"] == "job_1"
    assert client.get_render("r_1")["id"] == "r_1"
    assert client.cancel_job("job_1")["status"] == "cancelled"
    assert client.cancel_job("job_1", expected_version=2)["status"] == "cancelled"

    submit_call = transport.calls[0]
    assert submit_call["method"] == "POST"
    assert submit_call["url"] == "http://studio.test/api/v1/renders"
    assert submit_call["headers"]["Idempotency-Key"] == "key-render"
    assert body_json(submit_call) == {
        "type": "first_frame",
        "prompt": "a dog on the beach",
        "frames": 24,
        "fps": 24.0,
        "engine": "mock",
    }
    cancel_no_body = transport.calls[2]
    assert cancel_no_body["method"] == "POST"
    assert cancel_no_body["body"] is None
    assert "Content-Type" not in cancel_no_body["headers"]
    cancel_with_version = transport.calls[3]
    assert body_json(cancel_with_version) == {"expected_version": 2}


def test_job_api_error_maps_code_and_details():
    client, _transport, _sleeps = make_client(
        [
            response(
                {
                    "code": "job_not_cancellable",
                    "message": "job not cancellable",
                    "details": {"state": "cancelled"},
                },
                status=409,
                headers={"X-Request-ID": "req-header"},
            )
        ]
    )
    with pytest.raises(ApiError) as excinfo:
        client.cancel_job("job_1")
    error = excinfo.value
    assert error.code == "job_not_cancellable"
    assert error.details == {"state": "cancelled"}
    assert error.request_id == "req-header"
    assert error.method == "POST"
    assert error.path == "/jobs/job_1/cancel"
    assert error.retryable is False


def test_wait_for_job_polls_until_terminal_state():
    now = [0.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    transport = FakeTransport(
        [
            response({"id": "job_1", "status": "queued"}),
            response({"id": "job_1", "status": "running"}),
            response({"id": "job_1", "status": "succeeded", "result": {"ok": True}}),
        ]
    )
    client = Client(
        "http://studio.test/api/v1",
        TOKEN,
        transport=transport,
        sleep=sleep,
        clock=lambda: now[0],
    )
    job = client.wait_for_job("job_1", timeout=10.0, poll_interval=0.25)
    assert job["status"] == "succeeded"
    assert len(transport.calls) == 3
    assert sleeps == [0.25, 0.25]


def test_wait_for_job_returns_failed_and_cancelled_jobs_without_raising():
    for status in ("failed", "cancelled", "parked"):
        client, _transport, _sleeps = make_client(
            [response({"id": "job_x", "status": status})]
        )
        assert client.wait_for_job("job_x", timeout=1.0, poll_interval=0.1)["status"] == status


def test_wait_for_job_timeout_raises_wait_timeout_error():
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    transport = FakeTransport(
        [
            response({"id": "job_1", "status": "queued"}),
            response({"id": "job_1", "status": "running"}),
            response({"id": "job_1", "status": "running"}),
        ]
    )
    client = Client(
        "http://studio.test/api/v1",
        TOKEN,
        transport=transport,
        sleep=sleep,
        clock=lambda: now[0],
    )
    with pytest.raises(WaitTimeoutError) as excinfo:
        client.wait_for_job("job_1", timeout=0.2, poll_interval=0.15)
    error = excinfo.value
    assert error.code == "wait_timeout"
    assert error.details["job_id"] == "job_1"
    assert error.details["last_status"] in ("queued", "running")
    assert error.details["timeout_seconds"] == 0.2

    client, _transport, _sleeps = make_client([])
    with pytest.raises(TelaStudioError) as invalid:
        client.wait_for_job("job_1", timeout=-1)
    assert invalid.value.code == "invalid_input"
    with pytest.raises(TelaStudioError) as invalid:
        client.wait_for_job("job_1", poll_interval=0)
    assert invalid.value.code == "invalid_input"


# -------------------------------------------------------------------- QA


def test_review_queue_and_audit_report():
    client, transport, _sleeps = make_client(
        [
            response([{"id": "rv1", "gate": "Q2", "status": "pending"}]),
            response([{"id": "rv2"}]),
            response({"episode_id": "e1", "total_reviews": 0, "gates": {}}),
        ]
    )
    assert client.review_queue(subject_type="render", gate="Q2", status="pending") == [
        {"id": "rv1", "gate": "Q2", "status": "pending"}
    ]
    assert query(transport.calls[0]) == {
        "subject_type": ["render"],
        "gate": ["Q2"],
        "status": ["pending"],
    }
    assert client.review_queue() == [{"id": "rv2"}]
    assert query(transport.calls[1]) == {}
    assert client.get_audit_report("e1")["episode_id"] == "e1"
    assert transport.calls[2]["url"].endswith("/episodes/e1/audit-report")


# ---------------------------------------------------------- delivery / exports


def test_deliver_and_resolve_export():
    client, transport, _sleeps = make_client(
        [
            response({"delivery_id": "dlv_1", "version": 1}, headers={"x-request-id": "r1"}),
            response({"format": "edl", "content": "<edl/>"}),
        ]
    )
    delivered = client.deliver(
        "EP01",
        cut_id="cut_1",
        mode="strict",
        template="1080p",
        burn_in=False,
        include_stems=False,
        note=None,
        idempotency_key="key-deliver",
    )
    assert delivered["delivery_id"] == "dlv_1"
    deliver_call = transport.calls[0]
    assert deliver_call["url"] == "http://studio.test/api/v1/episodes/EP01/deliver"
    assert deliver_call["headers"]["Idempotency-Key"] == "key-deliver"
    assert body_json(deliver_call) == {
        "cut_id": "cut_1",
        "mode": "strict",
        "template": "1080p",
        "burn_in": False,
        "include_stems": False,
    }
    assert client.resolve_export("EP01", format="edl", force=True, cut_id="cut_1") == {
        "format": "edl",
        "content": "<edl/>",
    }
    assert query(transport.calls[1]) == {
        "format": ["edl"],
        "force": ["true"],
        "cut_id": ["cut_1"],
    }


def test_resolve_export_defaults_omit_force_and_cut_id():
    client, transport, _sleeps = make_client([response({"format": "fcpxml"})])
    client.resolve_export("EP01")
    assert query(transport.calls[0]) == {"format": ["fcpxml"]}


# ----------------------------------------------------------------- webhooks


def test_webhook_outbox_list_and_resend():
    client, transport, _sleeps = make_client(
        [
            response({"count": 1, "items": [{"id": "ob1"}]}),
            response({"outbox_id": "ob1", "webhook": {"status": "delivered"}}),
        ]
    )
    assert client.list_webhook_outbox(status="failed", episode_id="EP1", limit=10) == {
        "count": 1,
        "items": [{"id": "ob1"}],
    }
    assert query(transport.calls[0]) == {
        "status": ["failed"],
        "episode_id": ["EP1"],
        "limit": ["10"],
    }
    assert client.resend_webhook("ob1")["webhook"]["status"] == "delivered"
    assert transport.calls[1]["method"] == "POST"
    assert transport.calls[1]["url"].endswith("/webhooks/outbox/ob1/resend")
    assert transport.calls[1]["body"] is None


# --------------------------------------------------------------- pagination


def test_list_assets_page_metadata_and_iter_assets():
    page1 = response(
        [{"id": "a1"}, {"id": "a2"}],
        headers={
            "X-Total-Count": "5",
            "X-Limit": "2",
            "X-Offset": "0",
            "X-Next-Offset": "2",
        },
    )
    page2 = response(
        [{"id": "a3"}, {"id": "a4"}],
        headers={
            "X-Total-Count": "5",
            "X-Limit": "2",
            "X-Offset": "2",
            "X-Next-Offset": "4",
        },
    )
    page3 = response(
        [{"id": "a5"}],
        headers={"X-Total-Count": "5", "X-Limit": "2", "X-Offset": "4"},
    )
    client, transport, _sleeps = make_client([page1, page2, page3])
    page = client.list_assets(limit=2, offset=0, kind="render")
    assert isinstance(page, Page)
    assert page.items == [{"id": "a1"}, {"id": "a2"}]
    assert page.total == 5
    assert page.limit == 2
    assert page.offset == 0
    assert page.next_offset == 2
    assert page.has_more is True
    assert page.to_dict()["has_more"] is True
    assert query(transport.calls[0]) == {
        "kind": ["render"],
        "limit": ["2"],
        "offset": ["0"],
    }

    client, transport, _sleeps = make_client([page1, page2, page3])
    items = list(client.iter_assets(limit=2, kind="render"))
    assert [item["id"] for item in items] == ["a1", "a2", "a3", "a4", "a5"]
    assert [query(call)["offset"] for call in transport.calls] == [["0"], ["2"], ["4"]]


def test_list_assets_infers_next_offset_when_header_missing():
    client, _transport, _sleeps = make_client(
        [response([{"id": "a1"}], headers={"X-Total-Count": "3"})]
    )
    page = client.list_assets(limit=1, offset=0)
    assert page.total == 3
    assert page.limit == 1
    assert page.offset == 0
    assert page.next_offset == 1

    client, _transport, _sleeps = make_client([response([])])
    page = client.list_assets()
    assert page.items == []
    assert page.has_more is False


# --------------------------------------------------------- errors / retries


def test_api_error_shapes_and_http_fallbacks():
    client, _transport, _sleeps = make_client(
        [response({"detail": "plain detail"}, status=422)]
    )
    with pytest.raises(ApiError) as excinfo:
        client.health()
    assert excinfo.value.code == "http_422"
    assert excinfo.value.message == "plain detail"

    client, _transport, _sleeps = make_client(
        [response(raw=b"not json at all", status=500)]
    )
    with pytest.raises(ApiError) as excinfo:
        client.health()
    assert excinfo.value.code == "http_500"
    assert excinfo.value.status_code == 500
    assert excinfo.value.message == "Tela Studio API returned HTTP 500"
    assert excinfo.value.details == {"body": "not json at all"}

    client, _transport, _sleeps = make_client(
        [
            response(
                raw=f"proxy failure for {TOKEN} Bearer {TOKEN}".encode(),
                status=500,
                headers={"content-type": "text/html"},
            )
        ]
    )
    with pytest.raises(ApiError) as excinfo:
        client.health()
    assert "proxy failure" in excinfo.value.details["body"]
    assert TOKEN not in json.dumps(excinfo.value.to_dict())
    assert "[REDACTED]" in excinfo.value.details["body"]

    client, _transport, _sleeps = make_client(
        [
            response(
                {"code": "invalid_input", "message": "invalid input", "fields": ["name"]},
                status=422,
            )
        ]
    )
    with pytest.raises(ApiError) as excinfo:
        client.create_series("")
    assert excinfo.value.code == "invalid_input"
    assert excinfo.value.details == {"fields": ["name"]}


def test_non_json_empty_or_malformed_2xx_raises_invalid_response():
    client, _transport, _sleeps = make_client(
        [
            response(
                raw=b"<html><body>login</body></html>",
                status=200,
                headers={"content-type": "text/html; charset=utf-8"},
            )
        ]
    )
    with pytest.raises(ApiError) as excinfo:
        client.health()
    assert excinfo.value.code == "invalid_response"
    assert excinfo.value.status_code == 200
    assert excinfo.value.details == {"content_type": "text/html; charset=utf-8"}
    assert excinfo.value.method == "GET" and excinfo.value.path == "/health"

    client, _transport, _sleeps = make_client(
        [response(raw=b"{not valid json", status=200)]
    )
    with pytest.raises(ApiError) as excinfo:
        client.health()
    assert excinfo.value.code == "invalid_response"
    assert excinfo.value.details["content_type"] == "application/json"
    assert excinfo.value.details["body"] == "{not valid json"

    client, _transport, _sleeps = make_client([response(raw=b"", status=200)])
    with pytest.raises(ApiError) as excinfo:
        client.health()
    assert excinfo.value.code == "invalid_response"
    assert excinfo.value.details == {"content_type": "application/json"}

    client, _transport, _sleeps = make_client(
        [response(raw=b"", status=200, headers={"content-type": "text/plain"})]
    )
    with pytest.raises(ApiError) as excinfo:
        client.health()
    assert excinfo.value.code == "invalid_response"
    assert excinfo.value.details == {"content_type": "text/plain"}

    # 204 No Content is the only empty-body success case.
    client, _transport, _sleeps = make_client([response(raw=b"", status=204)])
    raw = client.request("DELETE", "/x")
    assert raw.status_code == 204 and raw.data is None and raw.text == ""

    client, _transport, _sleeps = make_client([response(raw=b"", status=204)])
    assert client.health() == {}

    client, _transport, _sleeps = make_client(
        [response(raw=b"", status=200, headers={"content-type": "text/plain"})]
    )
    raw = client.request("HEAD", "/x")
    assert raw.status_code == 200 and raw.data is None

    client, _transport, _sleeps = make_client(
        [response({"ok": True}, headers={"content-type": "application/json; charset=utf-8"})]
    )
    assert client.health() == {"ok": True}

    # Missing content-type is tolerated only when the body is valid JSON.
    client, _transport, _sleeps = make_client([HttpResponse(200, {}, b'{"ok": true}')])
    assert client.health() == {"ok": True}
    client, _transport, _sleeps = make_client([HttpResponse(200, {}, b"<html>login</html>")])
    with pytest.raises(ApiError) as excinfo:
        client.health()
    assert excinfo.value.code == "invalid_response"
    assert excinfo.value.details["content_type"] is None


def test_low_level_request_accepts_raw_non_json_and_sse_responses():
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><circle r="2"/></svg>'
    client, _transport, _sleeps = make_client(
        [response(raw=svg, status=200, headers={"content-type": "image/svg+xml"})]
    )
    raw = client.request("GET", "/assets/a1/thumb")
    assert raw.status_code == 200
    assert raw.data is None
    assert raw.body == svg and raw.content == svg
    assert raw.text == svg.decode("utf-8")
    assert raw.header("Content-Type") == "image/svg+xml"
    assert raw.ok is True

    # expect_json=True opts into the strict wrapped-method validation.
    client, _transport, _sleeps = make_client(
        [response(raw=svg, status=200, headers={"content-type": "image/svg+xml"})]
    )
    with pytest.raises(ApiError) as excinfo:
        client.request("GET", "/assets/a1/thumb", expect_json=True)
    assert excinfo.value.code == "invalid_response"
    assert excinfo.value.status_code == 200

    # SSE text/event-stream is returned raw for manual parsing.
    sse = b'retry: 2000\nid: 1\ndata: {"type": "job.done"}\n\n'
    client, _transport, _sleeps = make_client(
        [response(raw=sse, status=200, headers={"content-type": "text/event-stream"})]
    )
    raw = client.request("GET", "/events", params={"since": 0})
    assert raw.data is None
    assert raw.text == sse.decode("utf-8")
    assert raw.body == sse

    # Empty non-JSON 200 bodies are also fine for raw callers; JSON is parsed
    # opportunistically when the content type is JSON.
    client, _transport, _sleeps = make_client(
        [response(raw=b"", status=200, headers={"content-type": "text/plain"})]
    )
    raw = client.request("GET", "/empty")
    assert raw.status_code == 200 and raw.body == b"" and raw.text == "" and raw.data is None

    client, _transport, _sleeps = make_client([response({"ok": True})])
    raw = client.request("GET", "/json")
    assert raw.data == {"ok": True}
    assert raw.body == b'{"ok": true}'

    # Raw bytes are scrubbed if they contain the configured token.
    leak = f'data: {{"token": "{TOKEN}"}}\n\n'.encode()
    client, _transport, _sleeps = make_client(
        [response(raw=leak, status=200, headers={"content-type": "text/event-stream"})]
    )
    raw = client.request("GET", "/events")
    assert TOKEN not in raw.text
    assert TOKEN.encode() not in raw.body
    assert b"[REDACTED]" in raw.body


def test_public_request_escape_hatch_and_path_validation():
    client, transport, _sleeps = make_client(
        [response({"ok": True}, headers={"x-total-count": "7"})]
    )
    raw = client.request("get", "/custom", params={"a": True, "b": None, "c": 2})
    assert raw.status_code == 200
    assert raw.data == {"ok": True}
    assert raw.header("X-Total-Count") == "7"
    assert query(transport.calls[0]) == {"a": ["true"], "c": ["2"]}
    with pytest.raises(TelaStudioError) as excinfo:
        client.request("GET", "relative")
    assert excinfo.value.code == "invalid_input"
    with pytest.raises(TelaStudioError) as excinfo:
        client.request("GET", "/x", idempotency_key="  ")
    assert excinfo.value.code == "invalid_input"


def test_get_retries_on_retryable_status_and_honors_retry_after():
    client, transport, sleeps = make_client(
        [
            response({"code": "request_timeout"}, status=408),
            response({"code": "unavailable"}, status=503),
            response({"code": "rate_limited"}, status=429, headers={"Retry-After": "1.5"}),
            response({"id": "s1"}),
        ],
        retries=3,
    )
    assert client.get_series("s1") == {"id": "s1"}
    assert len(transport.calls) == 4
    assert sleeps == [0.5, 1.0, 1.5]


def test_retry_exhaustion_raises_last_api_error():
    client, transport, sleeps = make_client(
        [
            response({"code": "unavailable"}, status=503),
            response({"code": "unavailable"}, status=503),
            response({"code": "unavailable"}, status=503),
        ],
        retries=2,
        retry_backoff=0.25,
    )
    with pytest.raises(ApiError) as excinfo:
        client.health()
    assert excinfo.value.code == "unavailable"
    assert excinfo.value.status_code == 503
    assert excinfo.value.retryable is True
    assert len(transport.calls) == 3
    assert sleeps == [0.25, 0.5]


def test_non_retryable_client_errors_are_not_retried():
    for status, code in ((400, "bad_request"), (409, "stale_version")):
        client, transport, sleeps = make_client(
            [response({"code": code}, status=status)]
        )
        with pytest.raises(ApiError) as excinfo:
            client.health()
        assert excinfo.value.code == code
        assert len(transport.calls) == 1
        assert sleeps == []

    client, transport, sleeps = make_client(
        [response({"code": "internal_error"}, status=500)]
    )
    with pytest.raises(ApiError) as excinfo:
        client.health()
    assert excinfo.value.code == "internal_error"
    assert len(transport.calls) == 1
    assert sleeps == []


def test_post_retried_only_with_idempotency_key():
    client, transport, sleeps = make_client(
        [response({"code": "unavailable"}, status=503)]
    )
    with pytest.raises(ApiError):
        client.submit_render("prompt")
    assert len(transport.calls) == 1
    assert sleeps == []

    client, transport, sleeps = make_client(
        [
            response({"code": "unavailable"}, status=503),
            response({"job_id": "job_1"}, status=202),
        ]
    )
    assert (
        client.submit_render("prompt", idempotency_key="key-1")["job_id"] == "job_1"
    )
    assert len(transport.calls) == 2
    assert sleeps == [0.5]
    assert all(
        call["headers"]["Idempotency-Key"] == "key-1" for call in transport.calls
    )

    client, transport, sleeps = make_client(
        [
            response({"code": "unavailable"}, status=503),
            response({"version": 1}),
        ]
    )
    assert (
        client.put_script(
            "e1", {"segments": []}, expected_version=0, idempotency_key="k-put"
        )["version"]
        == 1
    )
    assert len(transport.calls) == 2


def test_timeout_and_connection_errors_map_to_transport_error():
    client, transport, sleeps = make_client(
        [TransportSendError("timed out", timeout=True), response({"status": "ok"})]
    )
    assert client.health() == {"status": "ok"}
    assert len(transport.calls) == 2
    assert sleeps == [0.5]

    client, transport, sleeps = make_client(
        [
            TransportSendError("timed out", timeout=True),
            TransportSendError("timed out", timeout=True),
            TransportSendError("timed out", timeout=True),
        ],
        retries=2,
    )
    with pytest.raises(TransportError) as excinfo:
        client.health()
    error = excinfo.value
    assert error.code == "upstream_timeout"
    assert error.status_code is None
    assert error.details["endpoint"] == "GET /health"
    assert error.details["attempts"] == 3
    assert len(transport.calls) == 3
    assert sleeps == [0.5, 1.0]

    client, transport, _sleeps = make_client(
        [TransportSendError("connection refused")],
        retries=0,
    )
    with pytest.raises(TransportError) as excinfo:
        client.health()
    assert excinfo.value.code == "upstream_unreachable"

    client, transport, _sleeps = make_client([TimeoutError("boom")], retries=0)
    with pytest.raises(TransportError) as excinfo:
        client.health()
    assert excinfo.value.code == "upstream_timeout"


def test_post_transport_failure_not_retried_without_key():
    client, transport, sleeps = make_client(
        [TransportSendError("timed out", timeout=True)],
        retries=2,
    )
    with pytest.raises(TransportError) as excinfo:
        client.submit_render("prompt")
    assert excinfo.value.code == "upstream_timeout"
    assert len(transport.calls) == 1
    assert sleeps == []


def test_per_request_timeout_overrides_client_default():
    client, transport, _sleeps = make_client(
        [response({"status": "ok"}), response({"status": "ok"})],
        timeout=3.5,
    )
    client.health()
    client.request("GET", "/health", timeout=9.0)
    assert transport.calls[0]["timeout"] == 3.5
    assert transport.calls[1]["timeout"] == 9.0
    with pytest.raises(TelaStudioError) as excinfo:
        client.request("GET", "/health", timeout=0)
    assert excinfo.value.code == "invalid_input"


def test_retry_after_caps_and_http_date_are_supported():
    client, _transport, sleeps = make_client(
        [
            response({"code": "rate_limited"}, status=429, headers={"Retry-After": "999"}),
            response({"status": "ok"}),
        ]
    )
    client.health()
    assert sleeps == [30.0]

    client, _transport, sleeps = make_client(
        [
            response({"code": "rate_limited"}, status=429, headers={"Retry-After": "garbage"}),
            response({"status": "ok"}),
        ]
    )
    client.health()
    assert sleeps == [0.5]


def test_system_status_history_and_openapi_methods():
    client, transport, _sleeps = make_client(
        [
            response({"status": "ok"}),
            response({"path": "/data"}),
            response({"status": "available", "gpus": []}),
            response({"status": "available", "samples": []}),
            response({"status": "unknown"}),
            response({"status": "empty", "entries": []}),
            response({"path_count": 182}),
            response({"status": "none", "backups": []}),
        ]
    )
    assert client.get_system_status(recent_limit=3)["status"] == "ok"
    assert query(transport.calls[-1]) == {"recent_limit": ["3"]}
    assert client.get_system_disk()["path"] == "/data"
    assert transport.calls[-1]["url"].endswith("/system/disk")
    assert client.get_system_gpu()["status"] == "available"
    assert transport.calls[-1]["url"].endswith("/system/gpu")
    assert client.get_gpu_history(hours=12.5, limit=50, gpu_index=2)["samples"] == []
    assert query(transport.calls[-1]) == {
        "hours": ["12.5"],
        "limit": ["50"],
        "gpu_index": ["2"],
    }
    assert client.get_c_scan_status()["status"] == "unknown"
    assert client.get_c_scan_history(
        limit=5, include_findings=False, alerts_only=True
    )["entries"] == []
    assert query(transport.calls[-1]) == {
        "limit": ["5"],
        "include_findings": ["false"],
        "alerts_only": ["true"],
    }
    assert client.get_openapi_summary()["path_count"] == 182
    assert client.list_system_backups()["status"] == "none"
    assert len(transport.calls) == 8


def test_resolve_bridge_auto_and_character_similarity_methods():
    client, transport, _sleeps = make_client(
        [
            response({"episode_id": "EP01", "runs": []}),
            response({"episode_id": "EP01", "resolve_bridge_auto": {"run_id": "rba_1"}}, status=202),
            response({"backend": "local", "best_match": None}),
        ]
    )
    assert client.get_resolve_bridge_auto("EP01", limit=5)["runs"] == []
    assert transport.calls[-1]["url"].split("?")[0].endswith("/episodes/EP01/resolve-bridge/auto")
    assert query(transport.calls[-1]) == {"limit": ["5"]}
    retried = client.retry_resolve_bridge_auto("EP01", "rba_1")
    assert retried["resolve_bridge_auto"]["run_id"] == "rba_1"
    assert transport.calls[-1]["method"] == "POST"
    assert transport.calls[-1]["url"].endswith(
        "/episodes/EP01/resolve-bridge/auto/rba_1/retry"
    )
    similarity = client.character_similarity(
        "char_1",
        candidate_ids=["char_2"],
        threshold=0.75,
        mode="text",
        include_details=False,
    )
    assert similarity["backend"] == "local"
    assert transport.calls[-1]["url"].endswith("/library/characters/char_1/similarity")
    assert body_json(transport.calls[-1]) == {
        "candidate_ids": ["char_2"],
        "threshold": 0.75,
        "mode": "text",
        "include_details": False,
    }


def test_blind_review_methods_and_raw_image_bytes():
    png = b"\x89PNG\r\n\x1a\nfixture"
    client, transport, _sleeps = make_client(
        [
            response({"id": "br_1", "items": []}, status=201),
            response({"id": "br_1", "items": []}),
            response({"session_id": "br_1", "done": False, "item": {"item_id": "it_1"}}),
            HttpResponse(200, normalize_headers({"content-type": "image/png"}), png),
            response({"recorded": True, "progress": {"answered": 1, "total": 1}}),
            response({"closed": True}),
            response({"conclusion": "candidate"}),
        ]
    )
    created = client.create_blind_review(
        [{"base_image": "a.png", "candidate_image": "b.png", "prompt": "cat"}],
        title="Review",
        series_id="ollie",
        idempotency_key="br-create",
    )
    assert created["id"] == "br_1"
    assert body_json(transport.calls[-1]) == {
        "pairs": [{"base_image": "a.png", "candidate_image": "b.png", "prompt": "cat"}],
        "title": "Review",
        "series_id": "ollie",
    }
    assert transport.calls[-1]["headers"]["Idempotency-Key"] == "br-create"
    assert client.get_blind_review("br_1")["id"] == "br_1"
    assert client.next_blind_review_item("br_1")["item"]["item_id"] == "it_1"
    assert client.get_blind_review_image("br_1", "it_1", "a") == png
    assert transport.calls[-1]["method"] == "GET"
    assert transport.calls[-1]["url"].endswith(
        "/training/blind-reviews/br_1/items/it_1/image/a"
    )
    voted = client.submit_blind_review_vote(
        "br_1", "it_1", "a", idempotency_key="br-vote"
    )
    assert voted["recorded"] is True
    assert body_json(transport.calls[-1]) == {"item_id": "it_1", "vote": "a"}
    assert client.close_blind_review("br_1", idempotency_key="br-close")["closed"] is True
    assert client.get_blind_review_aggregate(
        "br_1", include_unblinded=True
    )["conclusion"] == "candidate"
    assert query(transport.calls[-1]) == {"include_unblinded": ["true"]}
