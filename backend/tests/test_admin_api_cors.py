"""CORS middleware: env allowlist, preflight and normal response headers."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.admin_api.cors import DEFAULT_CORS_ORIGINS, cors_origins
from app.core.config import Settings
from app.main import create_app


def _client(tmp_path):
    return TestClient(create_app(Settings(data_root=tmp_path / "tela")))


def test_cors_default_origins_preflight_and_normal_headers(tmp_path, monkeypatch):
    monkeypatch.delenv("TELA_CORS_ORIGINS", raising=False)
    assert cors_origins({}) == list(DEFAULT_CORS_ORIGINS)
    with _client(tmp_path) as client:
        preflight = client.options(
            "/api/v1/health",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization, Content-Type, Idempotency-Key",
            },
        )
        assert preflight.status_code == 200
        assert (
            preflight.headers["access-control-allow-origin"]
            == "http://localhost:5173"
        )
        allow_methods = preflight.headers["access-control-allow-methods"]
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            assert method in allow_methods
        assert "*" not in allow_methods
        allow_headers = preflight.headers["access-control-allow-headers"].lower()
        for header in ("authorization", "content-type", "idempotency-key"):
            assert header in allow_headers
        assert "access-control-allow-credentials" not in preflight.headers

        # second default origin also allowed
        preflight_local = client.options(
            "/api/v1/health",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert preflight_local.status_code == 200
        assert (
            preflight_local.headers["access-control-allow-origin"]
            == "http://127.0.0.1:5173"
        )

        # normal response gets CORS header and keeps the API response intact
        normal = client.get("/api/v1/health", headers={"Origin": "http://localhost:5173"})
        assert normal.status_code == 200
        assert normal.json() == {"status": "ok"}
        assert (
            normal.headers["access-control-allow-origin"]
            == "http://localhost:5173"
        )
        assert normal.headers["x-request-id"]
        assert normal.headers.get("access-control-allow-credentials") is None

        # error responses from auth also carry CORS headers for allowed origins
        unauthorized = client.get(
            "/api/v1/series", headers={"Origin": "http://localhost:5173"}
        )
        assert unauthorized.status_code == 401
        assert (
            unauthorized.headers["access-control-allow-origin"]
            == "http://localhost:5173"
        )

        # non-browser clients (no Origin) see unchanged behavior, no CORS header
        plain_health = client.get("/api/v1/health")
        assert plain_health.status_code == 200
        assert "access-control-allow-origin" not in plain_health.headers
        plain_unauthorized = client.get("/api/v1/series")
        assert plain_unauthorized.status_code == 401
        assert "access-control-allow-origin" not in plain_unauthorized.headers

        # disallowed origin: preflight rejected, simple response has no allow header
        evil_preflight = client.options(
            "/api/v1/health",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization",
            },
        )
        assert evil_preflight.status_code == 400
        assert "access-control-allow-origin" not in evil_preflight.headers
        evil_simple = client.get(
            "/api/v1/health", headers={"Origin": "https://evil.example"}
        )
        assert evil_simple.status_code == 200
        assert "access-control-allow-origin" not in evil_simple.headers

        # disallowed method / header on an allowed origin are rejected
        bad_method = client.options(
            "/api/v1/health",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "TRACE",
            },
        )
        assert bad_method.status_code == 400
        bad_header = client.options(
            "/api/v1/health",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-Not-Allowed",
            },
        )
        assert bad_header.status_code == 400


def test_cors_env_allowlist_rejects_wildcard_and_malformed(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "TELA_CORS_ORIGINS",
        " https://studio.example , https://admin.example/ , * , null , javascript:alert(1) , not-a-url ",
    )
    assert cors_origins() == ["https://studio.example", "https://admin.example"]
    with _client(tmp_path) as client:
        for origin in ("https://studio.example", "https://admin.example"):
            preflight = client.options(
                "/api/v1/health",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "PATCH",
                    "Access-Control-Request-Headers": "Authorization, Idempotency-Key",
                },
            )
            assert preflight.status_code == 200
            assert preflight.headers["access-control-allow-origin"] == origin
            normal = client.get("/api/v1/health", headers={"Origin": origin})
            assert normal.status_code == 200
            assert normal.headers["access-control-allow-origin"] == origin

        for origin in (
            "http://localhost:5173",  # defaults are replaced by explicit env allowlist
            "https://evil.example",
            "null",
        ):
            response = client.get("/api/v1/health", headers={"Origin": origin})
            assert response.status_code == 200
            assert "access-control-allow-origin" not in response.headers
            preflight = client.options(
                "/api/v1/health",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert preflight.status_code == 400

    # wildcard-only configuration falls back to the safe localhost defaults
    monkeypatch.setenv("TELA_CORS_ORIGINS", "*")
    assert cors_origins() == list(DEFAULT_CORS_ORIGINS)
    monkeypatch.setenv("TELA_CORS_ORIGINS", "null, *, https://*.example")
    assert cors_origins() == list(DEFAULT_CORS_ORIGINS)
    monkeypatch.setenv("TELA_CORS_ORIGINS", "")
    assert cors_origins() == list(DEFAULT_CORS_ORIGINS)

    # wildcard config never emits Access-Control-Allow-Origin: *
    monkeypatch.setenv("TELA_CORS_ORIGINS", "*")
    with _client(tmp_path / "wildcard") as client:
        preflight = client.options(
            "/api/v1/health",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert preflight.status_code == 400
        assert preflight.headers.get("access-control-allow-origin") != "*"
        allowed = client.get(
            "/api/v1/health", headers={"Origin": "http://localhost:5173"}
        )
        assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"

