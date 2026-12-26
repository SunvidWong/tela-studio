"""Contract smoke: every frontend Playwright route fixture exists in backend OpenAPI."""

from __future__ import annotations

import json
from pathlib import Path

from app.audio_api.serializers import serialize_asset as serialize_audio_asset
from app.audio_api.serializers import serialize_voice
from app.core.config import Settings
from app.library.repository import serialize_asset as serialize_library_asset
from app.library.repository import serialize_character, serialize_model, serialize_scene
from app.main import create_app
from app.training.serializers import serialize_dataset, serialize_job, serialize_skill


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
        # 本地 ComfyUI 生圖
        ("GET", "/api/v1/images/comfyui/status"),
        ("GET", "/api/v1/images/presets"),
        ("POST", "/api/v1/images/generate"),
        ("GET", "/api/v1/images/jobs/{job_id}"),
        ("POST", "/api/v1/images/jobs/{job_id}/cancel"),
        ("GET", "/api/v1/images/history"),
        # 影片換臉 / 換人（本地 ComfyUI H3 FaceRefine）
        ("GET", "/api/v1/face-swap/status"),
        ("POST", "/api/v1/face-swap/jobs"),
        ("GET", "/api/v1/face-swap/jobs/{job_id}"),
        ("POST", "/api/v1/face-swap/jobs/{job_id}/cancel"),
        ("GET", "/api/v1/face-swap/history"),
        # ComfyUI 視頻生成（SingularityV3）
        ("GET", "/api/v1/comfyui-video/status"),
        ("GET", "/api/v1/comfyui-video/templates"),
        ("POST", "/api/v1/comfyui-video/jobs"),
        ("GET", "/api/v1/comfyui-video/jobs/{job_id}"),
        ("GET", "/api/v1/comfyui-video/jobs/{job_id}/progress"),
        ("POST", "/api/v1/comfyui-video/jobs/{job_id}/cancel"),
        ("GET", "/api/v1/comfyui-video/history"),
        # Webhook 訂閱管理
        ("GET", "/api/v1/webhooks"),
        ("POST", "/api/v1/webhooks"),
        ("GET", "/api/v1/webhooks/{webhook_id}"),
        ("PATCH", "/api/v1/webhooks/{webhook_id}"),
        ("DELETE", "/api/v1/webhooks/{webhook_id}"),
        ("POST", "/api/v1/webhooks/{webhook_id}/test"),
        ("GET", "/api/v1/webhooks/{webhook_id}/deliveries"),
        # 每日報表／GPU 租約
        ("GET", "/api/v1/system/reports/daily"),
        ("POST", "/api/v1/system/reports:daily"),
        ("POST", "/api/v1/gpu/leases"),
        ("DELETE", "/api/v1/gpu/leases/{lease_id}"),
        # A/B 盲審
        ("POST", "/api/v1/training/blind-reviews"),
        ("GET", "/api/v1/training/blind-reviews/{session_id}"),
        ("POST", "/api/v1/training/blind-reviews/{session_id}/next"),
        ("GET", "/api/v1/training/blind-reviews/{session_id}/items/{item_id}/image/{side}"),
        ("POST", "/api/v1/training/blind-reviews/{session_id}/votes"),
        ("POST", "/api/v1/training/blind-reviews/{session_id}/close"),
        ("GET", "/api/v1/training/blind-reviews/{session_id}/aggregate"),
        # 角色相似度／artifact・render 刪除
        ("POST", "/api/v1/library/characters/{character_id}/similarity"),
        ("DELETE", "/api/v1/artifacts/{id}"),
        ("DELETE", "/api/v1/renders/{id}"),
        # 專案體檢＋模型接入助手
        ("GET", "/api/v1/health/project"),
        ("GET", "/api/v1/providers/setup"),
        ("POST", "/api/v1/providers/setup:draft"),
        ("POST", "/api/v1/providers/setup:test"),
        ("POST", "/api/v1/providers/setup:save"),
        # tela-ui3：系統彙總／GPU 歷史／C: 掃描歷史／OpenAPI 摘要
        ("GET", "/api/v1/system/status"),
        ("GET", "/api/v1/system/gpu/history"),
        ("GET", "/api/v1/system/c-scan/history"),
        ("GET", "/api/v1/system/openapi-summary"),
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


def _samples() -> dict:
    samples_path = (
        Path(__file__).resolve().parents[2] / "frontend" / "e2e" / "fixture-samples.json"
    )
    assert samples_path.is_file(), f"missing fixture samples: {samples_path}"
    return json.loads(samples_path.read_text(encoding="utf-8"))


def _assert_key_shape(record: dict, expected: dict, label: str) -> None:
    """Assert a fixture record has the same top-level keys as the backend serializer."""
    assert isinstance(record, dict), f"{label} must be an object"
    expected_keys = set(expected)
    actual_keys = set(record)
    assert expected_keys - actual_keys == set(), (
        f"{label} missing backend serializer keys: {sorted(expected_keys - actual_keys)}"
    )
    assert actual_keys - expected_keys == set(), (
        f"{label} has extra keys not emitted by backend serializer: "
        f"{sorted(actual_keys - expected_keys)}"
    )


def _string_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def test_frontend_fixture_samples_match_backend_response_shapes(tmp_path):
    """Key E2E fixtures (imported by mock-api.ts) must match backend response shapes.

    The FastAPI routers return plain dicts (OpenAPI response schemas for these
    GETs are ``{}``), so the contract is checked against the backend's actual
    response serializers instead of the empty OpenAPI response schema.
    """
    samples = _samples()
    required_samples = {
        "voices",
        "audio_tracks",
        "delivery_gate",
        "training_datasets",
        "training_jobs",
        "training_skills",
        "library_characters",
        "library_scenes",
        "library_models",
        "library_assets",
    }
    assert required_samples <= set(samples)

    base_row = {
        "id": "fixture",
        "name": "fixture",
        "kind": "lora",
        "path": "models/fixture.safetensors",
        "prompt_tokens_json": "[]",
        "reference_images_json": "[]",
        "tags_json": "[]",
        "metadata_json": "{}",
        "version": 1,
    }
    expected_shapes = {
        "voices": serialize_voice({}),
        "audio_tracks": serialize_audio_asset(None, {}, voices={}),
        "training_datasets": serialize_dataset({}),
        "training_jobs": serialize_job({}),
        "training_skills": serialize_skill({}),
        "library_characters": serialize_character(base_row),
        "library_scenes": serialize_scene(base_row),
        "library_models": serialize_model(base_row, tmp_path),
        "library_assets": serialize_library_asset(base_row),
    }
    for key, expected in expected_shapes.items():
        rows = samples[key]
        assert isinstance(rows, list) and rows, f"{key} sample must be a non-empty list"
        for index, record in enumerate(rows):
            _assert_key_shape(record, expected, f"{key}[{index}]")

    gate = samples["delivery_gate"]
    _assert_key_shape(
        gate,
        {"ok": False, "episode_id": None, "checked": 0, "allowed": [], "blocked": []},
        "delivery_gate",
    )
    assert isinstance(gate["ok"], bool)
    assert gate["episode_id"] is None or isinstance(gate["episode_id"], str)
    assert isinstance(gate["checked"], int) and gate["checked"] >= 0
    assert _string_list(gate["allowed"])
    assert isinstance(gate["blocked"], list)
    for index, item in enumerate(gate["blocked"]):
        _assert_key_shape(item, {"asset_id": None, "reasons": []}, f"delivery_gate.blocked[{index}]")
        assert item["asset_id"] is None or isinstance(item["asset_id"], str)
        assert _string_list(item["reasons"]) and item["reasons"]

    voice_expected_consent = serialize_voice({})["consent"]
    for index, voice in enumerate(samples["voices"]):
        _assert_key_shape(voice["consent"], voice_expected_consent, f"voices[{index}].consent")
        _assert_key_shape(
            voice["consent_valid"],
            {"dubbing": {}, "clone": {}},
            f"voices[{index}].consent_valid",
        )
        for scope in ("dubbing", "clone"):
            entry = voice["consent_valid"][scope]
            _assert_key_shape(
                entry, {"valid": False, "reasons": []}, f"voices[{index}].consent_valid.{scope}"
            )
            assert isinstance(entry["valid"], bool)
            assert _string_list(entry["reasons"])
        assert _string_list(voice["tags"])
        assert isinstance(voice["metadata"], dict)
        assert isinstance(voice["voice_design"], dict)
        assert isinstance(voice["version"], int)

    for asset in samples["audio_tracks"]:
        assert _string_list(asset["voice_ids"])
        assert _string_list(asset["delivery_reasons"])
        assert isinstance(asset["deliverable"], bool)
        assert isinstance(asset["metadata"], dict)
        assert isinstance(asset["version"], int)
        assert asset["duration_sec"] is None or isinstance(asset["duration_sec"], (int, float))
        assert asset["lufs"] is None or isinstance(asset["lufs"], (int, float))
        assert asset["true_peak_db"] is None or isinstance(asset["true_peak_db"], (int, float))

    for index, dataset in enumerate(samples["training_datasets"]):
        for key in ("item_count", "train_count", "val_count", "negative_count", "version"):
            assert isinstance(dataset[key], int), f"training_datasets[{index}].{key}"
        assert dataset["manifest"] is None or isinstance(dataset["manifest"], dict)
        assert dataset["consent"] is None or isinstance(dataset["consent"], dict)

    for index, job in enumerate(samples["training_jobs"]):
        _assert_key_shape(
            job["gpu"],
            {"mode": "", "vram_mb": None, "lease_id": None, "lease_token": None, "leased": False},
            f"training_jobs[{index}].gpu",
        )
        assert isinstance(job["gpu"]["mode"], str)
        assert job["gpu"]["vram_mb"] is None or isinstance(job["gpu"]["vram_mb"], int)
        assert isinstance(job["gpu"]["leased"], bool)
        for key in ("env_lock", "config", "metrics", "result", "artifact"):
            assert isinstance(job[key], dict), f"training_jobs[{index}].{key}"
        assert isinstance(job["progress"], (int, float))
        assert isinstance(job["version"], int)

    skill_card_shape = serialize_skill({})["model_card"]
    for index, skill in enumerate(samples["training_skills"]):
        _assert_key_shape(skill["model_card"], skill_card_shape, f"training_skills[{index}].model_card")
        for key in ("compatible_engine_versions", "known_failures", "prohibited_uses", "tags"):
            assert _string_list(skill[key])
        assert skill["last_eval"] is None or isinstance(skill["last_eval"], dict)
        if isinstance(skill["last_eval"], dict):
            _assert_key_shape(
                skill["last_eval"],
                {
                    "id": None,
                    "verdict": None,
                    "metrics": None,
                    "thresholds_met": None,
                    "seed": None,
                    "ab_blind_review": None,
                },
                f"training_skills[{index}].last_eval",
            )
        assert skill["baked"] is None or isinstance(skill["baked"], dict)
        assert skill["trigger_word_conflict"] is False or isinstance(
            skill["trigger_word_conflict"], bool
        )
        assert isinstance(skill["version"], int)

    for character in samples["library_characters"]:
        assert _string_list(character["prompt_tokens"])
        assert _string_list(character["tags"])
        assert isinstance(character["reference_images"], list)
        assert isinstance(character["version"], int)
    for scene in samples["library_scenes"]:
        assert _string_list(scene["prompt_tokens"])
        assert _string_list(scene["tags"])
        assert isinstance(scene["reference_images"], list)
        assert isinstance(scene["version"], int)

    license_shape = serialize_library_asset(base_row)["license"]
    for index, model in enumerate(samples["library_models"]):
        _assert_key_shape(model["license"], license_shape, f"library_models[{index}].license")
        assert isinstance(model["availability"], bool)
        assert isinstance(model["metadata"], dict)
        assert _string_list(model["tags"])
        assert isinstance(model["version"], int)
    for index, asset in enumerate(samples["library_assets"]):
        _assert_key_shape(asset["license"], license_shape, f"library_assets[{index}].license")
        assert isinstance(asset["size_bytes"], int)
        assert isinstance(asset["metadata"], dict)
        assert _string_list(asset["tags"])
        assert isinstance(asset["version"], int)
