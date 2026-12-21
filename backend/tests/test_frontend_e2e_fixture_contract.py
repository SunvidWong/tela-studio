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
    assert len(routes) >= 150, "fixture route manifest looks unexpectedly small"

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

    required_families = {
        ("GET", "/api/v1/audio/tracks"),
        ("GET", "/api/v1/audio/delivery-gate"),
        ("POST", "/api/v1/audio/music:generate"),
        ("POST", "/api/v1/voices:design"),
        ("POST", "/api/v1/voices/{voice_id}/consent"),
        ("POST", "/api/v1/dubbing/jobs"),
        ("GET", "/api/v1/training/skills"),
        ("POST", "/api/v1/training/jobs/{job_id}/eval"),
        ("POST", "/api/v1/library/uploads"),
        ("GET", "/api/v1/library/assets/{asset_id}/content"),
        ("POST", "/api/v1/episodes/{episode_id}/prompt-tasks"),
    }
    missing_families = required_families - seen
    assert not missing_families, (
        "fixture manifest missing expanded-page routes: "
        + ", ".join(f"{method} {path}" for method, path in sorted(missing_families))
    )


def test_frontend_e2e_specs_visit_all_fifteen_live_pages():
    e2e_dir = Path(__file__).resolve().parents[2] / "frontend" / "e2e"
    spec_files = sorted(e2e_dir.glob("*.spec.ts"))
    assert len(spec_files) >= 15, f"expected >= 15 Playwright specs, found {len(spec_files)}"
    contents = "\n".join(path.read_text(encoding="utf-8") for path in spec_files)
    route_ids = (
        "overview",
        "series",
        "script",
        "episode",
        "prompts",
        "jobs",
        "review",
        "timeline",
        "music",
        "voice",
        "assets",
        "models",
        "agent-api",
        "training",
        "settings",
    )
    missing = [route_id for route_id in route_ids if f"gotoRoute(page, '{route_id}')" not in contents]
    assert not missing, f"live pages without a Playwright spec visiting them: {missing}"
