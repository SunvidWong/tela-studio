"""Contract smoke: every frontend Playwright route fixture exists in backend OpenAPI."""

from __future__ import annotations

import json
from pathlib import Path

from app.core.config import Settings
from app.main import create_app


def test_frontend_e2e_fixture_routes_exist_in_backend_openapi(tmp_path):
    manifest_path = (
        Path(__file__).resolve().parents[2]
        / "frontend"
        / "e2e"
        / "fixture-routes.json"
    )
    assert manifest_path.is_file(), f"missing fixture manifest: {manifest_path}"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["basePath"] == "/api/v1"
    routes = manifest["routes"]
    assert len(routes) >= 40, "fixture route manifest looks unexpectedly small"

    app = create_app(Settings(data_root=tmp_path))
    available = {
        (method.upper(), path)
        for path, methods in app.openapi()["paths"].items()
        for method in methods
    }

    missing: list[str] = []
    seen: set[tuple[str, str]] = set()
    for route in routes:
        method = str(route["method"]).upper()
        path = str(route["path"])
        assert method in {"GET", "POST", "PUT", "PATCH", "DELETE"}, (method, path)
        assert path.startswith("/api/v1/"), path
        assert (method, path) not in seen, f"duplicate fixture route: {method} {path}"
        seen.add((method, path))
        if (method, path) not in available:
            missing.append(f"{method} {path}")

    assert not missing, (
        "frontend E2E fixture routes missing from backend OpenAPI: " + ", ".join(missing)
    )
