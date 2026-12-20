"""Tests for the default VLM shadow runner and frame extraction (no real network)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.auth import provision
from app.core.errors import Error
from app.providers.base import ProviderError, ProviderTimeout, ReconciliationRequired
from app.providers.fake import FakeProvider
from app.providers.ledger import Price
from app.providers.routing import SeriesPolicy, Target, TaskRoute
from app.reviews import migrations, repository, vlm_runner
from app.reviews.vlm_runner import (
    FfmpegFrameExtractor,
    FrameExtractionResult,
    LazyVlmRunner,
    ProviderVlmRunner,
    parse_vlm_output,
)

BASE = "/api/v1"


def _ensure(client):
    migrations.ensure_schema(client.app.state.db)


def _seed_render(client, render_id="r1", *, path="clip.mp4", version=1):
    _ensure(client)
    with client.app.state.db.write() as db:
        db.execute(
            """INSERT OR REPLACE INTO render(id,shot_id,prompt_id,version,path,status)
               VALUES(?,?,?,?,?,?)""",
            (render_id, "s", "p", version, path, "done"),
        )
    return render_id


def _login(client, agent="vlm-reviewer", scopes=("read", "review"), series=("a",)):
    holder = {}
    with client.app.state.db.write() as db:
        provision(
            db,
            agent,
            list(scopes),
            lambda token: holder.setdefault("token", token),
            None if series is None else list(series),
        )
    client.headers["Authorization"] = "Bearer " + holder["token"]
    return holder["token"]


def _frame_file(path: Path, payload: bytes = b"\xff\xd8\xff\xe0fakejpeg") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return str(path)


class FakeExtractor:
    def __init__(self, frames, *, status="ok", error_code=None, reason=None):
        self.frames = tuple(frames)
        self.status = status
        self.error_code = error_code
        self.reason = reason
        self.calls = []

    def extract(self, video_path, *, count=6, output_dir=None):
        self.calls.append((video_path, count, output_dir))
        return FrameExtractionResult(
            frames=self.frames,
            status=self.status,
            error_code=self.error_code,
            reason=self.reason,
            metadata={"timestamps": [0.0, 2.0], "source": "fake"},
        )


def _fake_proc(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _vision_text(checks=None, summary="looks fine", confidence=0.8):
    payload = {
        "checks": checks
        if checks is not None
        else [
            {
                "name": "character_count",
                "verdict": "pass",
                "reason": "one Ollie",
                "confidence": 0.9,
                "evidence": {"frames": [0, 1]},
            },
            {
                "name": "action_happened",
                "verdict": "fail",
                "reason": "Ollie did not hop",
                "reason_code": "action_missing",
                "timecode": "00:03-00:05",
                "confidence": 0.6,
                "evidence": {"frames": [1]},
            },
        ],
        "summary": summary,
        "confidence": confidence,
    }
    return json.dumps(payload)


def _register_vision_provider(
    client,
    provider_id="visionfake",
    model="qwen3-vl:8b",
    *,
    text=None,
    local=True,
    error=None,
    snapshot=None,
):
    provider = FakeProvider(
        provider_id,
        [model],
        local=local,
        text=_vision_text() if text is None else text,
        error=error,
        model_snapshot=snapshot,
    )
    client.app.state.generation.providers.register(provider)
    return provider


# ---------------------------------------------------------------------------
# Frame extraction
# ---------------------------------------------------------------------------


def test_ffmpeg_frame_extractor_success_sandbox_and_unavailable(tmp_path):
    data_root = tmp_path / "tela"
    video = data_root / "renders" / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"fake-video")

    def runner(argv, **kwargs):
        target = Path(argv[-1])
        if "ffprobe" in Path(argv[0]).name:
            return _fake_proc(
                0,
                json.dumps({"format": {"duration": "12.0"}}),
            )
        target.write_bytes(b"\xff\xd8\xff\xe0jpeg")
        return _fake_proc(0)

    extractor = FfmpegFrameExtractor(
        data_root, ffmpeg="ffmpeg", ffprobe="ffprobe", runner=runner
    )
    result = extractor.extract(str(video), count=4)
    assert result.ok is True and result.status == "ok"
    assert len(result.frames) == 4
    for frame in result.frames:
        path = Path(frame)
        assert path.is_file()
        assert path.is_relative_to(data_root)
    assert result.metadata["timestamps"] == [0.0, 3.0, 6.0, 9.0]

    # Missing video -> structured unavailable, not an exception.
    missing = extractor.extract(str(data_root / "missing.mp4"))
    assert missing.status == "unavailable" and missing.error_code == "video_missing"
    assert missing.frames == ()

    # Output directory outside data_root is rejected by the sandbox.
    outside = extractor.extract(str(video), count=2, output_dir=str(tmp_path / "escape"))
    assert outside.status == "unavailable"
    assert outside.error_code == "path_outside_sandbox"

    # C: paths are refused (never write to C:).
    c_result = extractor.extract("C:/home/user/clip.mp4")
    assert c_result.status == "unavailable"
    assert c_result.error_code == "c_drive_forbidden"

    c_root = FfmpegFrameExtractor("C:/project-root", ffmpeg="ffmpeg", ffprobe="ffprobe")
    c_root_result = c_root.extract(str(video))
    assert c_root_result.error_code == "c_drive_forbidden"


def test_ffmpeg_frame_extractor_missing_tools_is_structured(tmp_path, monkeypatch):
    data_root = tmp_path / "tela"
    video = data_root / "clip.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"x")
    monkeypatch.setattr(vlm_runner, "find_binary", lambda *a, **k: None)
    extractor = FfmpegFrameExtractor(data_root)
    result = extractor.extract(str(video), count=2)
    assert result.status == "unavailable"
    assert result.error_code == "ffmpeg_unavailable"
    assert "ffmpeg" in result.reason and "ffprobe" in result.reason


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_parse_vlm_output_success_fenced_json_and_missing_checks():
    text = "```json\n" + _vision_text() + "\n```"
    result = parse_vlm_output(
        text,
        provider="ollama",
        model="qwen3-vl:8b",
        request_id="req-1",
        model_snapshot="qwen3-vl:8b@sha256:abc",
        checklist=["character_count", "action_happened", "scene_matches_first_frame"],
    )
    assert result.provider == "ollama" and result.model == "qwen3-vl:8b"
    assert result.model_snapshot == "qwen3-vl:8b@sha256:abc"
    by_name = {check.name: check for check in result.checks}
    assert by_name["character_count"].verdict.value == "pass"
    assert by_name["action_happened"].verdict.value == "fail"
    assert by_name["action_happened"].reason_code == "action_missing"
    assert by_name["action_happened"].timecode == "00:03-00:05"
    # Missing checklist item becomes unsure, never pass.
    assert by_name["scene_matches_first_frame"].verdict.value == "unsure"
    assert by_name["scene_matches_first_frame"].reason_code == "missing_check"
    assert result.confidence == 0.8


def test_parse_vlm_output_failure_is_always_unsure_never_pass():
    for text in ("not json at all", "", "```json\n{bad\n```", "[]"):
        result = parse_vlm_output(
            text,
            provider="ollama",
            model="qwen3-vl:8b",
            request_id="req-bad",
            checklist=["character_count", "action_happened"],
        )
        assert len(result.checks) == 2
        assert all(check.verdict.value == "unsure" for check in result.checks)
        assert all(
            check.reason_code in ("vlm_parse_error", "missing_check")
            for check in result.checks
        )
        assert result.suggested_verdict is None  # derived later, never pass here


def test_parse_vlm_output_sanitizes_leaked_json_fragments():
    # Real qwen3-vl runs leaked JSON fragments into timecode/summary strings.
    text = json.dumps(
        {
            "checks": [
                {
                    "name": "character_count",
                    "verdict": "pass",
                    "reason": "one Ollie",
                    "timecode": "}],",
                    "confidence": 0.9,
                },
                {
                    "name": "action_happened",
                    "verdict": "unsure",
                    "reason": ":[{",
                    "timecode": "00:03-00:05",
                    "confidence": 0.5,
                },
            ],
            "summary": ":[{",
        }
    )
    result = parse_vlm_output(
        text,
        provider="ollama",
        model="qwen3-vl:8b",
        request_id="req-leak",
        checklist=["character_count", "action_happened"],
    )
    by_name = {check.name: check for check in result.checks}
    assert by_name["character_count"].timecode is None
    assert by_name["action_happened"].timecode == "00:03-00:05"
    assert by_name["action_happened"].reason is None
    assert result.summary == "VLM shadow suggestion recorded; human confirmation required"
    assert result.authoritative is False


def test_parse_vlm_output_cleans_mixed_fragments_and_bounds_evidence():
    text = json.dumps(
        {
            "checks": [
                {
                    "name": "character_count",
                    "verdict": "pass",
                    "reason": 'one Ollie"},{"name',
                    "timecode": "00:00",
                    "confidence": 0.9,
                    "evidence": {"items": [f"value {i}" for i in range(40)]},
                },
                {
                    "name": "action_happened",
                    "verdict": "unsure",
                    "reason": "ok ]}",
                    "timecode": "00:01",
                    "confidence": 0.5,
                    "evidence": {"a": {"b": {"c": {"d": "too deep"}}}},
                },
                {
                    "name": "scene_matches_first_frame",
                    "verdict": "unsure",
                    "reason": "plain",
                    "timecode": "00:02",
                    "confidence": 0.4,
                    "evidence": "ok ]}",
                },
                {
                    "name": "no_text_or_stitching_artifacts",
                    "verdict": "pass",
                    "reason": "clean",
                    "timecode": "00:03",
                    "confidence": 0.8,
                    "evidence": {f"k{i}": "x" * 300 for i in range(10)},
                },
            ],
            "summary": "All good }], no issues",
        }
    )
    result = parse_vlm_output(
        text,
        provider="ollama",
        model="qwen3-vl:8b",
        request_id="req-mixed",
        checklist=[
            "character_count",
            "action_happened",
            "scene_matches_first_frame",
            "no_text_or_stitching_artifacts",
        ],
    )
    by_name = {check.name: check for check in result.checks}
    assert by_name["character_count"].reason == "one Ollie name"
    assert by_name["character_count"].evidence == {"truncated": True}
    assert by_name["action_happened"].reason == "ok"
    assert by_name["action_happened"].evidence == {"truncated": True}
    assert by_name["scene_matches_first_frame"].evidence == {"value": "ok"}
    assert by_name["no_text_or_stitching_artifacts"].evidence == {"truncated": True}
    assert result.summary == "All good no issues"


# ---------------------------------------------------------------------------
# ProviderVlmRunner (ProviderRouter / allowlist / ledger / snapshots)
# ---------------------------------------------------------------------------


def test_provider_runner_parses_vision_json_records_ledger_and_snapshot(client, tmp_path):
    provider = _register_vision_provider(client, snapshot="qwen3-vl:8b@snap-1")
    frame = _frame_file(tmp_path / "f0.jpg")
    route = TaskRoute(
        targets=(
            Target(
                provider="visionfake",
                model="qwen3-vl:8b",
                snapshot="qwen3-vl:8b@snap-1",
                price=Price(input_token=10, output_token=20, call=5),
            ),
        ),
        local_only=True,
    )
    runner = ProviderVlmRunner(
        client.app.state.generation.providers,
        route=route,
        max_frames=3,
        timeout=5,
    )
    result = runner.review(
        "r1",
        vlm_runner.VlmReviewRequest(
            checklist=["character_count", "action_happened"],
            frames=[frame],
            context={"series_id": "a"},
        ),
    )
    assert provider.calls == 1
    assert result.shadow is True
    assert result.provider == "visionfake"
    assert result.model == "qwen3-vl:8b"
    assert result.model_snapshot == "qwen3-vl:8b@snap-1"
    assert result.request_id == "fake-1"
    assert result.usage == {
        "input_tokens": 2,
        "output_tokens": 1,
        "calls": 1,
        "seconds": 0,
    }
    by_name = {check.name: check for check in result.checks}
    assert by_name["character_count"].verdict.value == "pass"
    assert by_name["action_happened"].verdict.value == "fail"

    records = client.app.state.generation.providers.ledger.records()
    assert len(records) == 1
    record = records[0]
    assert record["provider"] == "visionfake"
    assert record["model_snapshot"] == "qwen3-vl:8b@snap-1"
    assert record["request_id"] == "fake-1"
    assert record["status"] == "ok"
    assert json.loads(record["data_types_sent"]) == ["frames", "text"]
    assert record["content_hash"]
    assert json.loads(record["estimate"])["input_tokens"] == 1000 * 1 + 300
    # price: 2*10 + 1*20 + 1*5 = 45 microcredits
    assert record["actual_cost"] == 45
    assert result.cost_microcredits == 45


def test_provider_runner_parse_failure_returns_unsure_and_never_pass(client, tmp_path):
    _register_vision_provider(client, text="this is not json")
    frame = _frame_file(tmp_path / "f0.jpg")
    route = TaskRoute(
        targets=(Target("visionfake", "qwen3-vl:8b"),),
        local_only=True,
    )
    runner = ProviderVlmRunner(client.app.state.generation.providers, route=route)
    result = runner.review(
        "r1",
        vlm_runner.VlmReviewRequest(
            checklist=["character_count", "action_happened"],
            frames=[frame],
        ),
    )
    assert len(result.checks) == 2
    assert all(check.verdict.value == "unsure" for check in result.checks)
    assert "parsed" in (result.summary or "").lower()


def test_provider_runner_enforces_local_only_and_allowlist(client, tmp_path):
    _register_vision_provider(
        client, provider_id="remote-vl", model="remote-model", local=False
    )
    frame = _frame_file(tmp_path / "f0.jpg")
    remote_route = TaskRoute(
        targets=(
            Target(
                "remote-vl",
                "remote-model",
                snapshot="remote-model",
                price=Price(call=100),
            ),
        ),
        local_only=False,
        timeout=5,
    )
    request = vlm_runner.VlmReviewRequest(
        checklist=["character_count"], frames=[frame]
    )

    # Default policy is local-only -> external data egress blocked.
    blocked = ProviderVlmRunner(
        client.app.state.generation.providers, route=remote_route
    )
    with pytest.raises(Error) as excinfo:
        blocked.review("r1", request)
    assert excinfo.value.code == "data_egress_blocked"
    assert excinfo.value.status == 403

    # Explicit non-local policy without provider allowlist still blocks.
    no_allow = ProviderVlmRunner(
        client.app.state.generation.providers,
        route=remote_route,
        series_policy=SeriesPolicy(
            local_only=False, allowed_data_types=frozenset({"text", "frames"})
        ),
    )
    with pytest.raises(Error) as excinfo:
        no_allow.review("r1", request)
    assert excinfo.value.code == "data_egress_blocked"

    # Route local_only blocks even with allowlist.
    local_route = TaskRoute(
        targets=remote_route.targets, local_only=True, timeout=5
    )
    route_local = ProviderVlmRunner(
        client.app.state.generation.providers,
        route=local_route,
        series_policy=SeriesPolicy(
            local_only=False,
            allowed_providers=frozenset({"remote-vl"}),
            allowed_data_types=frozenset({"text", "frames"}),
        ),
    )
    with pytest.raises(Error) as excinfo:
        route_local.review("r1", request)
    assert excinfo.value.code == "data_egress_blocked"
    assert client.app.state.generation.providers.ledger.records() == []

    # Explicit per-series allowlist + data types allows the online call.
    allowed = ProviderVlmRunner(
        client.app.state.generation.providers,
        route=remote_route,
        series_policy=SeriesPolicy(
            local_only=False,
            allowed_providers=frozenset({"remote-vl"}),
            allowed_data_types=frozenset({"text", "frames"}),
        ),
    )
    result = allowed.review("r1", request)
    assert result.provider == "remote-vl"
    records = client.app.state.generation.providers.ledger.records()
    assert len(records) == 1
    assert json.loads(records[0]["data_types_sent"]) == ["frames", "text"]


def test_provider_runner_provider_failure_and_secret_redaction(client, tmp_path):
    secret = "sk-super-secret-provider-key-123456"
    _register_vision_provider(
        client,
        provider_id="broken-vl",
        model="broken-model",
        error=ProviderError(f"upstream 500 api_key={secret} Bearer {secret}"),
    )
    frame = _frame_file(tmp_path / "f0.jpg")
    route = TaskRoute(
        targets=(Target("broken-vl", "broken-model"),), local_only=True, timeout=5
    )
    runner = ProviderVlmRunner(client.app.state.generation.providers, route=route)
    with pytest.raises(Error) as excinfo:
        runner.review(
            "r1",
            vlm_runner.VlmReviewRequest(checklist=["character_count"], frames=[frame]),
        )
    assert excinfo.value.code == "provider_unavailable"
    assert excinfo.value.status == 503
    assert secret not in json.dumps(excinfo.value.details)
    assert secret not in str(excinfo.value)


def test_provider_runner_timeout_reports_provider_timeout_and_call_id(client, tmp_path):
    _register_vision_provider(
        client,
        provider_id="slow-vl",
        model="slow-model",
        error=ProviderTimeout("provider timeout"),
    )
    frame = _frame_file(tmp_path / "f0.jpg")
    route = TaskRoute(
        targets=(Target("slow-vl", "slow-model"),), local_only=True, timeout=1
    )
    runner = ProviderVlmRunner(
        client.app.state.generation.providers, route=route
    )
    with pytest.raises(Error) as excinfo:
        runner.review(
            "r1",
            vlm_runner.VlmReviewRequest(checklist=["character_count"], frames=[frame]),
        )
    assert excinfo.value.code == "provider_unavailable"
    assert excinfo.value.status == 503
    assert excinfo.value.details["reason"] == "provider_timeout"
    assert excinfo.value.details["call_id"]
    record = client.app.state.generation.providers.ledger.records()[-1]
    assert record["status"] == "pending"
    assert record["call_id"] == excinfo.value.details["call_id"]


def test_provider_runner_timeout_error_and_non_timeout_reconciliation(client, tmp_path):
    frame = _frame_file(tmp_path / "f0.jpg")
    route = TaskRoute(
        targets=(Target("broken-vl", "broken-model"),), local_only=True, timeout=1
    )
    request = vlm_runner.VlmReviewRequest(checklist=["character_count"], frames=[frame])

    _register_vision_provider(
        client, provider_id="broken-vl", model="broken-model", error=TimeoutError("slow")
    )
    runner = ProviderVlmRunner(client.app.state.generation.providers, route=route)
    with pytest.raises(Error) as excinfo:
        runner.review("r1", request)
    assert excinfo.value.details["reason"] == "provider_timeout"
    assert excinfo.value.details["call_id"]

    _register_vision_provider(
        client,
        provider_id="hold-vl",
        model="hold-model",
        error=ReconciliationRequired("missing usage"),
    )
    hold_route = TaskRoute(
        targets=(Target("hold-vl", "hold-model"),), local_only=True, timeout=1
    )
    runner2 = ProviderVlmRunner(client.app.state.generation.providers, route=hold_route)
    with pytest.raises(Error) as excinfo2:
        runner2.review("r1", request)
    assert excinfo2.value.details["reason"] == "reconciliation_required"
    assert excinfo2.value.details["call_id"]


def test_provider_runner_snapshot_mismatch_is_reported(client, tmp_path):
    _register_vision_provider(client, snapshot="different-snapshot")
    frame = _frame_file(tmp_path / "f0.jpg")
    route = TaskRoute(
        targets=(
            Target("visionfake", "qwen3-vl:8b", snapshot="expected-snapshot"),
        ),
        local_only=True,
    )
    runner = ProviderVlmRunner(client.app.state.generation.providers, route=route)
    with pytest.raises(Error) as excinfo:
        runner.review(
            "r1",
            vlm_runner.VlmReviewRequest(checklist=["character_count"], frames=[frame]),
        )
    assert excinfo.value.code == "model_snapshot_mismatch"
    record = client.app.state.generation.providers.ledger.records()[-1]
    assert record["status"] == "mismatch"


def test_provider_runner_uses_extractor_and_reports_unavailable(client, tmp_path):
    _register_vision_provider(client)
    frame = _frame_file(tmp_path / "f0.jpg")
    route = TaskRoute(
        targets=(Target("visionfake", "qwen3-vl:8b"),), local_only=True
    )
    extractor = FakeExtractor([frame])
    runner = ProviderVlmRunner(
        client.app.state.generation.providers,
        route=route,
        frame_extractor=extractor,
        max_frames=4,
        data_root=tmp_path,
    )
    request = vlm_runner.VlmReviewRequest(
        checklist=["character_count"],
        context={"render_path": str(tmp_path / "clip.mp4")},
    )
    result = runner.review("r1", request)
    assert extractor.calls == [(str(tmp_path / "clip.mp4"), 4, None)]
    assert result.checks[0].evidence.get("vlm_metadata", {}).get("frame_source") == "fake"

    unavailable = FakeExtractor(
        [], status="unavailable", error_code="ffmpeg_unavailable", reason="no ffmpeg"
    )
    runner2 = ProviderVlmRunner(
        client.app.state.generation.providers,
        route=route,
        frame_extractor=unavailable,
        data_root=tmp_path,
    )
    with pytest.raises(Error) as excinfo:
        runner2.review("r1", request)
    assert excinfo.value.code == "vlm_unavailable"
    assert excinfo.value.status == 503
    assert excinfo.value.details.get("reason") == "ffmpeg_unavailable"


# ---------------------------------------------------------------------------
# Lazy default runner + REST shadow route
# ---------------------------------------------------------------------------


def test_lazy_runner_unconfigured_returns_503_vlm_not_configured(client, monkeypatch):
    monkeypatch.delenv("TELA_VLM_PROVIDER", raising=False)
    monkeypatch.delenv("TELA_VLM_MODEL", raising=False)
    assert isinstance(client.app.state.vlm_runner, LazyVlmRunner)
    _seed_render(client, "r_unconfigured")
    _login(client)
    response = client.post(
        f"{BASE}/renders/r_unconfigured/vlm-review",
        json={},
        headers={"Idempotency-Key": "vlm-unconfigured"},
    )
    assert response.status_code == 503
    assert response.json()["code"] == "vlm_not_configured"
    with client.app.state.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM review WHERE mode='vlm_shadow'").fetchone()[0] == 0


def test_lazy_runner_missing_provider_returns_503_provider_unavailable(client, monkeypatch):
    monkeypatch.setenv("TELA_VLM_PROVIDER", "does-not-exist")
    monkeypatch.setenv("TELA_VLM_MODEL", "missing-model")
    _seed_render(client, "r_missing_provider")
    _login(client)
    response = client.post(
        f"{BASE}/renders/r_missing_provider/vlm-review",
        json={},
        headers={"Idempotency-Key": "vlm-missing-provider"},
    )
    assert response.status_code == 503
    assert response.json()["code"] == "provider_unavailable"
    with client.app.state.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM review WHERE mode='vlm_shadow'").fetchone()[0] == 0


def test_default_vlm_timeout_and_frame_count(client, monkeypatch):
    monkeypatch.delenv("TELA_VLM_TIMEOUT", raising=False)
    monkeypatch.delenv("TELA_VLM_MAX_FRAMES", raising=False)
    monkeypatch.setenv("TELA_VLM_PROVIDER", "fake")
    monkeypatch.setenv("TELA_VLM_MODEL", "fake-vl")
    built = LazyVlmRunner(client.app.state)._build_runner(vlm_runner.VlmReviewRequest())
    assert built.timeout == 600.0
    assert built.max_frames == 2
    bare = ProviderVlmRunner()
    assert bare.timeout == 600.0
    assert bare.max_frames == 2


def test_lazy_runner_env_config_via_api_records_shadow_and_usage(client, tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_VLM_PROVIDER", "fake")
    monkeypatch.setenv("TELA_VLM_MODEL", "fake-vl")
    frame = _frame_file(tmp_path / "frame.jpg")
    _seed_render(client, "r_lazy")
    pending = None
    with client.app.state.db.write() as db:
        pending = repository.open_review(db, "render", "r_lazy", "Q2", 1)
    _login(client)
    response = client.post(
        f"{BASE}/renders/r_lazy/vlm-review",
        json={"frames": [frame], "checklist": ["character_count", "action_happened"]},
        headers={"Idempotency-Key": "lazy-vlm-1"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["shadow"] is True
    assert data["authoritative"] is False
    assert data["provider"] == "fake" and data["model"] == "fake-vl"
    assert data["model_snapshot"] == "fake-vl"
    assert data["suggested_verdict"] == "unsure"  # default fake text "ok" is not JSON
    assert all(check["verdict"] == "unsure" for check in data["checks"])
    assert data["usage"]["input_tokens"] == 2 and data["usage"]["output_tokens"] == 1
    assert data["review_id"]

    # Pending manual Q2 row untouched (shadow never changes state).
    pending_after = client.get(f"{BASE}/reviews/{pending.id}").json()
    assert pending_after["status"] == "pending" and pending_after["verdict"] is None
    shadow = client.get(f"{BASE}/reviews/{data['review_id']}").json()
    assert shadow["status"] == "shadow" and shadow["mode"] == "vlm_shadow"
    assert shadow["authoritative"] is False
    assert shadow["evidence"]["model_snapshot"] == "fake-vl"
    assert shadow["evidence"]["request_id"] == "fake-1"
    assert shadow["evidence"]["shadow_only"] is True

    providers = client.app.state.generation.providers
    usage = providers.usage(task="review.vlm")
    assert usage["count"] == 1
    assert usage["items"][0]["provider"] == "fake"
    assert usage["items"][0]["data_types"] == ["frames", "text"]
    assert usage["items"][0]["model_snapshot"] == "fake-vl"


def test_provider_runner_api_shadow_never_changes_pending_even_all_pass(client, tmp_path):
    _register_vision_provider(
        client,
        text=_vision_text(
            checks=[
                {
                    "name": "character_count",
                    "verdict": "pass",
                    "confidence": 0.95,
                }
            ],
            summary="all pass",
            confidence=0.95,
        ),
    )
    frame = _frame_file(tmp_path / "frame.jpg")
    _seed_render(client, "r_api")
    with client.app.state.db.write() as db:
        pending = repository.open_review(db, "render", "r_api", "Q2", 1)
    route = TaskRoute(
        targets=(Target("visionfake", "qwen3-vl:8b"),), local_only=True
    )
    client.app.state.vlm_runner = ProviderVlmRunner(
        client.app.state.generation.providers, route=route
    )
    _login(client)
    response = client.post(
        f"{BASE}/renders/r_api/vlm-review",
        json={"frames": [frame], "checklist": ["character_count"]},
        headers={"Idempotency-Key": "vlm-all-pass"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["suggested_verdict"] == "pass" and data["shadow"] is True
    assert data["authoritative"] is False
    assert client.get(f"{BASE}/reviews/{pending.id}").json()["status"] == "pending"
    queue = client.get(f"{BASE}/reviews/queue?gate=Q2").json()
    assert [item["id"] for item in queue] == [pending.id]

    # No video path + no frames -> structured 503, no shadow row.
    _seed_render(client, "r_novideo", path=None)
    no_video = client.post(
        f"{BASE}/renders/r_novideo/vlm-review",
        json={"checklist": ["character_count"]},
        headers={"Idempotency-Key": "vlm-no-video"},
    )
    assert no_video.status_code == 503
    assert no_video.json()["code"] == "vlm_unavailable"
    with client.app.state.db.connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM review WHERE subject_id='r_novideo' AND mode='vlm_shadow'"
        ).fetchone()[0] == 0


def test_vlm_review_request_frames_missing_is_structured_503(client, tmp_path):
    _register_vision_provider(client)
    _seed_render(client, "r_missing_frame")
    route = TaskRoute(
        targets=(Target("visionfake", "qwen3-vl:8b"),), local_only=True
    )
    client.app.state.vlm_runner = ProviderVlmRunner(
        client.app.state.generation.providers, route=route
    )
    _login(client)
    response = client.post(
        f"{BASE}/renders/r_missing_frame/vlm-review",
        json={"frames": [str(tmp_path / "no-such-frame.jpg")]},
        headers={"Idempotency-Key": "vlm-missing-frame"},
    )
    assert response.status_code == 503
    assert response.json()["code"] == "vlm_unavailable"
    assert response.json()["details"]["reason"] == "frames_unavailable"


def test_vlm_review_replays_legacy_idempotent_response_with_authoritative(client, monkeypatch):
    _seed_render(client, "r_legacy")
    _login(client)
    legacy = {
        "provider": "ollama",
        "model": "qwen3-vl:8b",
        "request_id": "legacy-1",
        "checks": [
            {
                "name": "character_count",
                "verdict": "pass",
                "reason": "one",
                "reason_code": None,
                "timecode": None,
                "evidence": {},
                "confidence": 0.9,
            }
        ],
        "confidence": 0.9,
        "summary": "legacy",
        "suggested_verdict": "pass",
        "shadow": True,
        "review_id": "rv_legacy",
    }
    req = vlm_runner.VlmReviewRequest()
    content = ["POST", f"{BASE}/renders/r_legacy/vlm-review", req.model_dump(mode="json")]
    digest = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    with client.app.state.db.write() as db:
        user_id = db.execute(
            "SELECT id FROM api_key WHERE agent_name=?", ("vlm-reviewer",)
        ).fetchone()["id"]
        db.execute(
            "INSERT INTO idempotency(scope,key,content_hash,response_json,status) VALUES(?,?,?,?,?)",
            (user_id, "legacy-key", digest, json.dumps(legacy), 200),
        )

    class _NeverRunner:
        def review(self, render_id, request):
            raise AssertionError("runner must not be called on replay")

    client.app.state.vlm_runner = _NeverRunner()
    response = client.post(
        f"{BASE}/renders/r_legacy/vlm-review",
        json={},
        headers={"Idempotency-Key": "legacy-key"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["authoritative"] is False
    assert data["shadow"] is True
    assert data["review_id"] == "rv_legacy"
