"""SDK integration tests against the real FastAPI app (in-process TestClient).

The SDK's HTTP transport is swapped for a ``TestClient`` adapter so the real
FastAPI routes, auth/scope checks, SQLite state, mock generation engine and
delivery pipeline are exercised without opening a TCP port.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from tela_studio import ApiError, Client, Page
from tela_studio.transport import HttpResponse
from test_delivery_support import (
    add_review,
    create_approved_cut,
    seed_audio_asset,
    seed_render,
)
from test_pipeline_support import make_valid_storyboard

from app.core.auth import provision
from app.core.config import Settings
from app.main import create_app

BASE_URL = "http://tela.test/api/v1"


def _assert_gpu_payload(payload: dict) -> None:
    """Assert the product GPU probe contract for either host outcome.

    ``/system/gpu`` returns ``status="available"`` with parsed ``gpus`` when
    ``nvidia-smi`` succeeds (real Windows GPU hosts) and ``status="unknown"``
    with a reason and an empty ``gpus`` list when probing is unavailable,
    disabled or failed (e.g. macOS hosts without ``nvidia-smi``).
    """

    assert payload["status"] in ("available", "unknown")
    if payload["status"] == "available":
        assert payload["gpus"] and payload["count"] == len(payload["gpus"])
        assert payload["reason"] is None
    else:
        assert payload["gpus"] == [] and payload["count"] == 0
        assert payload["reason"]


class ClientTransportAdapter:
    """Adapt a FastAPI ``TestClient`` to the SDK transport protocol."""

    def __init__(self, client: TestClient):
        self.client = client
        self.calls: list[tuple[str, str]] = []

    def send(self, method, url, headers, body, timeout):
        parsed = urlsplit(url)
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        self.calls.append((method, path))
        response = self.client.request(
            method,
            path,
            headers=dict(headers),
            content=body,
        )
        return HttpResponse(
            response.status_code,
            dict(response.headers),
            response.content,
        )


def seed_tokens(app):
    tokens: dict[str, str] = {}
    with app.state.db.write() as db:
        provision(
            db,
            "sdk-admin",
            ["admin", "read", "produce", "review"],
            lambda token: tokens.setdefault("admin", token),
        )
        provision(
            db,
            "sdk-reader",
            ["read"],
            lambda token: tokens.setdefault("reader", token),
        )
    return tokens


@contextmanager
def sdk_env(tmp_path):
    app = create_app(Settings(data_root=Path(tmp_path) / "tela"))
    with TestClient(app, client=("127.0.0.1", 50000)) as test_client:
        tokens = seed_tokens(app)
        transport = ClientTransportAdapter(test_client)
        client = Client(BASE_URL, tokens["admin"], transport=transport)
        yield {
            "app": app,
            "test_client": test_client,
            "transport": transport,
            "tokens": tokens,
            "client": client,
        }


def test_sdk_series_episode_script_render_wait_and_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_GENERATION_WORKER", "1")
    monkeypatch.setenv("TELA_GENERATION_WORKER_INTERVAL", "0.01")
    with sdk_env(tmp_path) as env:
        client: Client = env["client"]
        app = env["app"]

        # health/status
        status = client.status()
        assert status["health"] == {"status": "ok"}
        assert "system" in status["host"]
        assert client.health() == {"status": "ok"}

        # series + episode write/read
        assert client.list_series() == []
        series = client.create_series(
            "SDK Series",
            id="s1",
            width=1376,
            height=768,
            aspect="16:9",
            segment_count=2,
            characters=["ollie", "pinch"],
            idempotency_key="sdk-series-1",
        )
        assert series["id"] == "s1"
        assert client.get_series("s1")["name"] == "SDK Series"
        replay = client.create_series(
            "SDK Series",
            id="s1",
            width=1376,
            height=768,
            aspect="16:9",
            segment_count=2,
            characters=["ollie", "pinch"],
            idempotency_key="sdk-series-1",
        )
        assert replay == series
        with pytest.raises(ApiError) as conflict:
            client.create_series("Different", idempotency_key="sdk-series-1")
        assert conflict.value.code == "idempotency_conflict"
        assert conflict.value.status_code == 409

        episode = client.create_episode(
            "s1",
            id="e1",
            number=1,
            title="Ep 1",
            target_sentences=["Hello, Ollie!"],
            segment_count=2,
            idempotency_key="sdk-episode-1",
        )
        assert episode["id"] == "e1"
        assert episode["series_id"] == "s1"
        shots = [shot["id"] for shot in episode["shots"]]
        assert shots == ["e1-01", "e1-02"]
        listed = client.list_episodes("s1")
        assert [item["id"] for item in listed] == ["e1"]
        fetched = client.get_episode("e1")
        assert [shot["id"] for shot in fetched["shots"]] == shots

        # script read + validated write
        current = client.get_script("e1")
        assert current["version"] == 0
        storyboard = make_valid_storyboard(
            shots, targets=("Hello, Ollie!",), characters=("ollie", "pinch")
        ).model_dump(mode="json")
        written = client.put_script(
            "e1",
            storyboard,
            expected_version=0,
            source="generated",
            idempotency_key="sdk-script-1",
        )
        assert written["version"] == 1
        assert client.get_script("e1")["version"] == 1

        # render submit -> wait (mock engine background worker) -> read
        submitted = client.submit_render(
            "a happy dog running on the sunny beach",
            type="video",
            frames=24,
            fps=24.0,
            engine="mock",
            idempotency_key="sdk-render-1",
        )
        assert submitted["status"] == "queued"
        assert submitted["job_id"] and submitted["render_id"]
        final = client.wait_for_job(
            submitted["job_id"], timeout=20.0, poll_interval=0.02
        )
        assert final["status"] == "succeeded", final.get("last_error")
        render = client.get_render(submitted["render_id"])
        assert render["id"] == submitted["render_id"]
        assert render["job_id"] == submitted["job_id"]
        assert client.get_job(submitted["job_id"])["status"] == "succeeded"

        # QA endpoints
        assert client.review_queue() == []
        report = client.get_audit_report("e1")
        assert report["episode_id"] == "e1"
        assert "gates" in report

        # gpu / leases / ops runs / webhook outbox / assets pagination
        gpu = client.get_gpu()
        _assert_gpu_payload(gpu)
        assert "gpus" in gpu
        assert "leases" in client.list_gpu_leases()
        ops = client.list_ops_runs()
        assert ops["runs"] == []
        with pytest.raises(ApiError) as ops_missing:
            client.get_ops_run("does-not-exist")
        assert ops_missing.value.code == "ops_run_not_found"
        assert ops_missing.value.status_code == 404
        outbox = client.list_webhook_outbox()
        assert outbox == {"count": 0, "items": []}
        page = client.list_assets(limit=10, offset=0)
        assert isinstance(page, Page)
        assert page.total is not None and page.total >= 1
        assert any(item.get("kind") == "render" for item in page.items)
        assert len(list(client.iter_assets(limit=1))) == page.total

        # delivery gate failure exposes API code + structured details
        with pytest.raises(ApiError) as gate:
            client.deliver("e1")
        assert gate.value.code == "delivery_gate_failed"
        assert gate.value.status_code == 409
        assert "gates" in gate.value.details
        assert "reasons" in gate.value.details
        assert gate.value.request_id
        assert gate.value.details["gates"][0]["gate"] == "cut_frozen"
        assert any(reason["code"] == "cut_not_frozen" for reason in gate.value.details["reasons"])

        # resolve-export requires a frozen cut
        with pytest.raises(ApiError) as export_error:
            client.resolve_export("e1")
        assert export_error.value.status_code == 409
        assert export_error.value.code in ("cut_not_frozen", "not_found")

        # auth / scope / validation / not-found errors
        bad_token_client = Client(
            BASE_URL, "wrong-token", transport=env["transport"]
        )
        with pytest.raises(ApiError) as unauthorized:
            bad_token_client.list_series()
        assert unauthorized.value.code == "unauthorized"
        assert unauthorized.value.status_code == 401

        reader_client = Client(
            BASE_URL, env["tokens"]["reader"], transport=env["transport"]
        )
        assert reader_client.list_series() == [series]
        with pytest.raises(ApiError) as forbidden:
            reader_client.create_series("Nope", idempotency_key="reader-1")
        assert forbidden.value.code == "forbidden"
        assert forbidden.value.status_code == 403

        with pytest.raises(ApiError) as missing:
            client.get_series("missing-series")
        assert missing.value.code == "not_found"
        assert missing.value.status_code == 404
        with pytest.raises(ApiError) as invalid:
            client.create_series("", idempotency_key="empty-name")
        assert invalid.value.code == "invalid_input"
        assert invalid.value.status_code == 422
        assert "fields" in invalid.value.details

        # worker job count sanity: the succeeded job is listed by the app
        with app.state.db.connect() as db:
            count = db.execute("SELECT COUNT(*) AS n FROM job").fetchone()["n"]
        assert count >= 1


def test_sdk_cancel_queued_job_and_duplicate_cancel_error(tmp_path):
    with sdk_env(tmp_path) as env:
        client: Client = env["client"]
        submitted = client.submit_render(
            "a cat sitting on a windowsill",
            frames=24,
            engine="mock",
            idempotency_key="sdk-cancel-1",
        )
        assert submitted["status"] == "queued"
        cancelled = client.cancel_job(submitted["job_id"])
        assert cancelled["status"] == "cancelled"
        with pytest.raises(ApiError) as excinfo:
            client.cancel_job(submitted["job_id"])
        assert excinfo.value.code == "job_not_cancellable"
        assert excinfo.value.details == {"state": "cancelled"}
        with pytest.raises(ApiError) as stale:
            client.cancel_job(submitted["job_id"], expected_version=999)
        assert stale.value.code in ("stale_version", "job_not_cancellable")


def _seed_delivery_ready(test_client: TestClient, token: str, tmp_path: Path) -> str:
    """Seed series/episode/shot/render/audio + approved Q3 cut for delivery."""

    app = test_client.app
    data_root = Path(app.state.settings.data_root)
    (data_root / "clips").mkdir(parents=True, exist_ok=True)
    (data_root / "audio").mkdir(parents=True, exist_ok=True)
    clip = data_root / "clips" / "r1.mp4"
    clip.write_bytes(b"dummy clip bytes")
    music = data_root / "audio" / "m1.wav"
    music.write_bytes(b"music-bytes")
    dialogue = data_root / "audio" / "d1.wav"
    dialogue.write_bytes(b"dialogue-bytes")
    storyboard = {
        "beats": [
            {
                "start_frame": 0,
                "end_frame": 147,
                "text": "Hello Ollie, let us begin.",
                "speaker": "Stella",
                "target": True,
            },
            {
                "start_frame": 147,
                "end_frame": 294,
                "text": "Great work today!",
                "speaker": "Ollie",
            },
        ]
    }
    with app.state.db.write() as db:
        db.execute(
            "INSERT INTO series(id,name,width,height,frame_count,fps,audio_policy) "
            "VALUES(?,?,?,?,?,?,?)",
            ("s1", "Ollie", 1376, 768, 294, 24, "native"),
        )
        db.execute(
            "INSERT INTO episode(id,series_id,status) VALUES(?,?,?)",
            ("EP01", "s1", "planned"),
        )
        db.execute(
            "INSERT INTO shot(id,episode_id,status,storyboard_json) VALUES(?,?,?,?)",
            ("s1-01", "EP01", "ready", json.dumps(storyboard)),
        )
    test_client.tmp_path = Path(tmp_path)
    seed_render(test_client, "r1", path=str(clip))
    seed_audio_asset(test_client, "m1", license_status="verified", path=str(music))
    seed_audio_asset(
        test_client,
        "d1",
        type="dialogue",
        license_status="verified",
        path=str(dialogue),
    )
    auth = {"Authorization": f"Bearer {token}"}
    previous = test_client.headers.get("Authorization")
    test_client.headers.update(auth)
    try:
        approved = create_approved_cut(
            test_client,
            ("r1",),
            tracks=[
                {"type": "dialogue", "asset_id": "d1", "version": 1, "path": str(dialogue)},
                {"type": "music", "asset_id": "m1", "version": 1, "path": str(music)},
            ],
            clips=[{"render_id": "r1", "trim_head_frames": 24}],
        )
        add_review(
            test_client,
            approved["id"],
            approved["version"],
            gate="Q3",
            verdict="pass",
            reviewer="alice",
        )
    finally:
        if previous is None:
            test_client.headers.pop("Authorization", None)
        else:
            test_client.headers["Authorization"] = previous
    return approved["id"]


def test_sdk_deliver_and_resolve_export_against_real_app(tmp_path):
    with sdk_env(tmp_path) as env:
        test_client: TestClient = env["test_client"]
        token = env["tokens"]["admin"]
        cut_id = _seed_delivery_ready(test_client, token, tmp_path)
        client = env["client"]
        delivered = client.deliver(
            "EP01",
            cut_id=cut_id,
            note="ship it",
            idempotency_key="sdk-deliver-1",
        )
        assert delivered["delivery_id"]
        assert delivered["idempotent_replay"] is False
        assert delivered["cut"]["id"] == cut_id
        assert delivered["gates"] and all(gate["passed"] for gate in delivered["gates"])
        manifest_path = Path(delivered["deliverables"]["manifest"]["path"])
        assert manifest_path.is_file()
        assert manifest_path.is_relative_to(Path(tmp_path))
        replay = client.deliver(
            "EP01",
            cut_id=cut_id,
            note="ship it",
            idempotency_key="sdk-deliver-1",
        )
        assert replay["delivery_id"] == delivered["delivery_id"]
        assert replay["idempotent_replay"] is False
        receipt_replay = client.deliver("EP01", cut_id=cut_id, note="ship it")
        assert receipt_replay["delivery_id"] == delivered["delivery_id"]
        assert receipt_replay["idempotent_replay"] is True
        with pytest.raises(ApiError) as mismatch:
            client.deliver(
                "EP01",
                cut_id=cut_id,
                note="changed note",
                idempotency_key="sdk-deliver-1",
            )
        assert mismatch.value.code == "idempotency_conflict"
        assert mismatch.value.status_code == 409

        export = client.resolve_export("EP01", format="fcpxml")
        assert export["episode_id"] == "EP01"
        assert export["format"] == "fcpxml"
        assert isinstance(export["content"], str)
        assert "<?xml" in export["content"]
        assert "validation" in export

        page = client.list_assets(limit=2, offset=0)
        assert isinstance(page, Page)
        assert page.total is not None and page.total >= 1
        assert len(page.items) <= 2
        all_assets = list(client.iter_assets(limit=2))
        assert len(all_assets) == page.total
        assert len({item.get("id") for item in all_assets}) == len(all_assets)

        # Backend-supported /assets filters actually narrow results.
        episode_page = client.list_assets(limit=100, episode_id="EP01")
        assert episode_page.total is not None
        assert 0 < episode_page.total < page.total
        assert all(item.get("episode_id") == "EP01" for item in episode_page.items)
        iter_episode = list(client.iter_assets(limit=1, episode_id="EP01"))
        assert {item["id"] for item in iter_episode} == {
            item["id"] for item in episode_page.items
        }
        missing_episode = client.list_assets(episode_id="EP-missing")
        assert missing_episode.items == [] and missing_episode.total == 0

        artifacts_page = client.list_assets(limit=100, source="delivery_artifact")
        assert artifacts_page.items and artifacts_page.total == len(artifacts_page.items)
        assert artifacts_page.total < page.total
        assert all(
            item["kind"] == "delivery_artifact"
            and item.get("source") == "delivery_artifact"
            for item in artifacts_page.items
        )
        render_page = client.list_assets(limit=100, source="render")
        assert [item["id"] for item in render_page.items] == ["r1"]
        assert render_page.items[0]["episode_id"] == "EP01"

        licensed_page = client.list_assets(limit=100, license_status="verified")
        assert licensed_page.items
        assert {item["id"] for item in licensed_page.items} == {"m1", "d1"}
        assert all(
            item["kind"] == "audio_asset" and item["license_status"] == "verified"
            for item in licensed_page.items
        )
        ready_page = client.list_assets(limit=100, status="ready")
        assert ready_page.items
        assert all(str(item.get("status")).lower() == "ready" for item in ready_page.items)
        assert ready_page.total < page.total
        unfiltered_match = client.list_assets(
            limit=100,
            kind="render",
            episode_id="EP01",
            status="rendered",
            source="render",
        )
        assert [item["id"] for item in unfiltered_match.items] == ["r1"]


def _tiny_png(rgb: tuple[int, int, int]) -> bytes:
    import struct
    import zlib

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    raw = b"\x00" + bytes(rgb)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def test_sdk_system_status_history_openapi_resolve_auto_and_similarity(tmp_path):
    with sdk_env(tmp_path) as env:
        client: Client = env["client"]
        status = client.get_system_status(recent_limit=2)
        assert status["status"] == "ok" and status["read_only"] is True
        assert status["service"] == {"status": "ok"}
        assert "disk" in status and "gpu" in status and "jobs" in status
        assert status["jobs"]["recent_renders"] == []
        assert "free_bytes" in client.get_system_disk()
        _assert_gpu_payload(client.get_system_gpu())
        history = client.get_gpu_history(hours=1, limit=10, gpu_index=0)
        # On a host with a working GPU probe (real Windows GPU host) the
        # preceding /system/gpu calls record history samples; otherwise the
        # fresh data root has no history yet.
        assert history["status"] in ("empty", "available")
        assert history["count"] == len(history["samples"])
        assert (history["status"] == "available") == bool(history["samples"])
        assert client.get_c_scan_status()["scan_executed"] is False
        c_history = client.get_c_scan_history(limit=5, include_findings=False)
        assert c_history["status"] == "empty" and c_history["entries"] == []
        assert c_history["paths_included"] is False
        summary = client.get_openapi_summary()
        assert summary["path_count"] >= 180
        assert summary["operation_count"] == summary["method_path_count"]
        assert any(group["group"] == "system" for group in summary["groups"])
        assert client.list_system_backups()["status"] == "none"

        client.create_series(
            "SDK Series", id="s1", segment_count=2, characters=["ollie", "pinch"],
            idempotency_key="sdk-series-sys",
        )
        client.create_episode("s1", id="e1", target_sentences=["Hello!"], idempotency_key="sdk-ep-sys")
        auto = client.get_resolve_bridge_auto("e1", limit=5)
        assert auto["episode_id"] == "e1" and auto["runs"] == []
        assert "auto_enabled" in auto and "options" in auto

        first = client.request(
            "POST", "/library/characters", json_body={"name": "Char One"}, expect_json=True
        ).data
        second = client.request(
            "POST", "/library/characters", json_body={"name": "Char Two"}, expect_json=True
        ).data
        similarity = client.character_similarity(
            first["id"], candidate_ids=[second["id"]], mode="text", include_details=True
        )
        assert similarity["backend"] == "local"
        assert similarity["advisory"] is True
        assert similarity["compared_count"] == 1
        assert similarity["comparisons"][0]["candidate"]["id"] == second["id"]
        assert similarity["best_match"]["candidate"]["id"] == second["id"]


def test_sdk_blind_review_session_flow(tmp_path):
    app = create_app(Settings(data_root=Path(tmp_path) / "tela"))
    with TestClient(app, client=("127.0.0.1", 50000)) as test_client:
        tokens: dict[str, str] = {}
        with app.state.db.write() as db:
            provision(
                db,
                "sdk-trainer",
                ["admin", "read", "train"],
                lambda token: tokens.setdefault("trainer", token),
            )
            provision(
                db,
                "sdk-reviewer",
                ["review"],
                lambda token: tokens.setdefault("reviewer", token),
            )
        transport = ClientTransportAdapter(test_client)
        trainer = Client(BASE_URL, tokens["trainer"], transport=transport)
        reviewer = Client(BASE_URL, tokens["reviewer"], transport=transport)
        root = Path(tmp_path) / "tela"
        images = root / "library" / "review"
        images.mkdir(parents=True, exist_ok=True)
        (images / "base.png").write_bytes(_tiny_png((255, 0, 0)))
        (images / "candidate.png").write_bytes(_tiny_png((0, 0, 255)))

        created = trainer.create_blind_review(
            [{"base_image": "library/review/base.png", "candidate_image": "library/review/candidate.png", "prompt": "red vs blue"}],
            title="SDK blind review",
            series_id=None,
            idempotency_key="sdk-blind-1",
        )
        assert created["id"].startswith("brs_")
        assert created["item_count"] == 1
        assert "salt" not in created
        organizer = trainer.get_blind_review(created["id"])
        assert organizer["items"][0]["a_is_candidate"] in (True, False)
        assert organizer["reviewer_count"] == 0

        item = reviewer.next_blind_review_item(created["id"])
        assert item["done"] is False
        item_id = item["item"]["id"]
        assert "a_url" in item["item"] and "b_url" in item["item"]
        assert "candidate_image" not in item["item"]
        image_bytes = reviewer.get_blind_review_image(created["id"], item_id, "a")
        assert image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
        voted = reviewer.submit_blind_review_vote(
            created["id"], item_id, "a", idempotency_key="sdk-vote-1"
        )
        assert voted["recorded"] is True and voted["progress"]["answered"] == 1
        assert reviewer.next_blind_review_item(created["id"])["done"] is True
        aggregate = trainer.get_blind_review_aggregate(created["id"])
        assert aggregate["items_voted"] == 1 and aggregate["votes_received"] == 1
        assert aggregate["counts"]["a"] == 1
        closed = trainer.close_blind_review(created["id"], idempotency_key="sdk-close-1")
        assert closed["closed"] is True
        with pytest.raises(ApiError) as closed_error:
            reviewer.next_blind_review_item(created["id"])
        assert closed_error.value.code == "blind_review_closed"
