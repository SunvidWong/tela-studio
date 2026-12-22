"""Backend serves the built Vite frontend (``frontend/dist``) on the same origin."""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.frontend import _safe_file, media_type_for, resolve_frontend_dist
from app.main import create_app


def _write_dist(root):
    (root / "assets").mkdir(parents=True)
    (root / "icons").mkdir()
    (root / "index.html").write_text(
        '<!doctype html><html><body><div id="root"></div>'
        '<script type="module" src="/assets/index-abc123.js"></script></body></html>',
        encoding="utf8",
    )
    (root / "assets" / "index-abc123.js").write_text(
        "console.log('tela');", encoding="utf8"
    )
    (root / "assets" / "index-abc123.css").write_text(
        "body{margin:0}", encoding="utf8"
    )
    (root / "assets" / "module-abc123.mjs").write_text(
        "export const x = 1;", encoding="utf8"
    )
    (root / "assets" / "logo-abc123.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf8"
    )
    (root / "assets" / "font-abc123.woff2").write_bytes(b"wOF2fake")
    (root / "assets" / "data-abc123.json").write_text("{}", encoding="utf8")
    (root / "sw.js").write_text("self.addEventListener('fetch', () => {});", encoding="utf8")
    (root / "manifest.webmanifest").write_text(
        '{"name":"Tela Studio","start_url":"/"}', encoding="utf8"
    )
    (root / "icons" / "icon-192.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")


def test_get_root_serves_built_frontend_and_assets(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    _write_dist(dist)
    monkeypatch.setenv("TELA_FRONTEND_DIST", str(dist))
    with TestClient(create_app(Settings(data_root=tmp_path / "data"))) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert root.headers["content-type"].startswith("text/html")
        assert root.headers["cache-control"] == "no-cache"
        assert root.headers["x-content-type-options"] == "nosniff"
        assert '<div id="root"></div>' in root.text
        assert "/assets/index-abc123.js" in root.text

        index = client.get("/index.html")
        assert index.status_code == 200 and index.text == root.text

        js = client.get("/assets/index-abc123.js")
        assert js.status_code == 200
        assert "javascript" in js.headers["content-type"]
        assert "immutable" in js.headers["cache-control"]
        assert js.text == "console.log('tela');"

        css = client.get("/assets/index-abc123.css")
        assert css.status_code == 200
        assert css.headers["content-type"].startswith("text/css")
        assert "immutable" in css.headers["cache-control"]

        sw = client.get("/sw.js")
        assert sw.status_code == 200
        assert sw.headers["cache-control"] == "no-cache"
        assert "javascript" in sw.headers["content-type"]

        manifest = client.get("/manifest.webmanifest")
        assert manifest.status_code == 200
        assert manifest.headers["content-type"].startswith("application/manifest+json")
        assert manifest.json()["name"] == "Tela Studio"

        icon = client.get("/icons/icon-192.png")
        assert icon.status_code == 200
        assert icon.content.startswith(b"\x89PNG")


def test_static_routes_do_not_shadow_api_docs_or_unknown_api_paths(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    _write_dist(dist)
    monkeypatch.setenv("TELA_FRONTEND_DIST", str(dist))
    with TestClient(create_app(Settings(data_root=tmp_path / "data"))) as client:
        assert client.get("/api/v1/health").json() == {"status": "ok"}
        assert client.get("/openapi.json").status_code == 200
        assert client.get("/docs").status_code == 200
        assert client.get("/api/v1/does-not-exist").status_code == 404
        assert client.get("/api/v1/engines").status_code == 401

        missing_asset = client.get("/assets/missing.js")
        assert missing_asset.status_code == 404
        assert missing_asset.json()["code"] == "not_found"


def test_missing_dist_returns_structured_503_with_hint(tmp_path, monkeypatch, caplog):
    missing = tmp_path / "not-built"
    monkeypatch.setenv("TELA_FRONTEND_DIST", str(missing))
    with TestClient(create_app(Settings(data_root=tmp_path / "data"))) as client:
        with caplog.at_level("WARNING", logger="tela.frontend"):
            response = client.get("/")
        assert response.status_code == 503
        body = response.json()
        assert body["code"] == "frontend_not_built"
        assert "dist" not in body["details"]
        assert str(missing.resolve()) not in response.text
        assert "npm run build" in body["details"]["hint"]
        assert any(str(missing.resolve()) in record.getMessage() for record in caplog.records)
        # API remains available even before the frontend is built.
        assert client.get("/api/v1/health").status_code == 200


def test_safe_file_rejects_traversal(tmp_path):
    base = tmp_path / "dist" / "assets"
    base.mkdir(parents=True)
    (base / "ok.js").write_text("ok", encoding="utf8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf8")
    assert _safe_file(base, "ok.js") == (base / "ok.js").resolve()
    assert _safe_file(base, "../secret.txt") is None
    assert _safe_file(base, "nested/../../secret.txt") is None
    assert _safe_file(base, "") is None
    assert _safe_file(base, "missing.js") is None


def test_resolve_frontend_dist_env_overrides_and_defaults(tmp_path, monkeypatch):
    custom = tmp_path / "custom-dist"
    resolved = resolve_frontend_dist(env={"TELA_FRONTEND_DIST": str(custom)})
    assert resolved == custom.resolve()

    relative = resolve_frontend_dist(env={"TELA_FRONTEND_DIST": "frontend/dist"})
    assert relative.name == "dist" and relative.parent.name == "frontend"

    data_root = tmp_path / "root"
    deployed = data_root / "app" / "frontend" / "dist"
    deployed.mkdir(parents=True)
    assert resolve_frontend_dist(data_root=data_root, env={}) == deployed.resolve()


def test_explicit_mime_table_wins_over_windows_registry(tmp_path, monkeypatch):
    import mimetypes

    dist = tmp_path / "dist"
    _write_dist(dist)
    monkeypatch.setenv("TELA_FRONTEND_DIST", str(dist))
    # Simulate a Windows registry mapping that would make module scripts fail.
    monkeypatch.setattr(mimetypes, "guess_type", lambda name: ("text/plain", None))
    assert media_type_for("app.js") == "text/javascript; charset=utf-8"
    assert media_type_for("app.mjs") == "text/javascript; charset=utf-8"
    assert media_type_for("style.css") == "text/css; charset=utf-8"
    assert media_type_for("app.svg") == "image/svg+xml"
    assert media_type_for("font.woff2") == "font/woff2"
    with TestClient(create_app(Settings(data_root=tmp_path / "data"))) as client:
        js = client.get("/assets/index-abc123.js")
        assert js.status_code == 200
        assert js.headers["content-type"] == "text/javascript; charset=utf-8"
        mjs = client.get("/assets/module-abc123.mjs")
        assert mjs.headers["content-type"] == "text/javascript; charset=utf-8"
        css = client.get("/assets/index-abc123.css")
        assert css.headers["content-type"] == "text/css; charset=utf-8"
        svg = client.get("/assets/logo-abc123.svg")
        assert svg.headers["content-type"] == "image/svg+xml"
        font = client.get("/assets/font-abc123.woff2")
        assert font.headers["content-type"] == "font/woff2"
        data = client.get("/assets/data-abc123.json")
        assert data.headers["content-type"] == "application/json; charset=utf-8"


def test_head_requests_supported_for_frontend_and_assets(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    _write_dist(dist)
    monkeypatch.setenv("TELA_FRONTEND_DIST", str(dist))
    with TestClient(create_app(Settings(data_root=tmp_path / "data"))) as client:
        for path in ("/", "/index.html", "/sw.js", "/manifest.webmanifest", "/assets/index-abc123.js"):
            response = client.head(path)
            assert response.status_code == 200, path
            assert response.content == b"", path
            assert int(response.headers["content-length"]) > 0, path
        head_asset = client.head("/assets/index-abc123.js")
        assert "immutable" in head_asset.headers["cache-control"]


@pytest.mark.parametrize(
    "path",
    [
        "/assets/..%2f..%2fsecret.txt",
        "/assets/%2e%2e/%2e%2e/secret.txt",
        "/assets/..%5c..%5csecret.txt",
        "/assets//etc/passwd",
        "/assets/",
        "/assets",
        "/favicon.ico",
        "/some-client-route",
    ],
)
def test_http_traversal_and_unknown_paths_rejected(tmp_path, monkeypatch, path):
    dist = tmp_path / "dist"
    _write_dist(dist)
    (tmp_path / "secret.txt").write_text("top secret", encoding="utf8")
    monkeypatch.setenv("TELA_FRONTEND_DIST", str(dist))
    with TestClient(create_app(Settings(data_root=tmp_path / "data"))) as client:
        response = client.get(path)
        assert response.status_code == 404, (path, response.text)
        assert "top secret" not in response.text


def test_http_symlink_escaping_dist_is_rejected(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    _write_dist(dist)
    secret = tmp_path / "secret.txt"
    secret.write_text("outside secret", encoding="utf8")
    link = dist / "assets" / "link.txt"
    try:
        os.symlink(secret, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not available on this platform")
    monkeypatch.setenv("TELA_FRONTEND_DIST", str(dist))
    with TestClient(create_app(Settings(data_root=tmp_path / "data"))) as client:
        response = client.get("/assets/link.txt")
        assert response.status_code == 404
        assert response.json()["code"] == "not_found"
        assert "outside secret" not in response.text
