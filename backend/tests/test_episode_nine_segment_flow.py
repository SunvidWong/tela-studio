"""Full-episode (9 segments) pipeline regression test (no GPU / no ffmpeg).

Covers the multi-segment path that differs from the single-shot drills:

* series with 12.25s segments and ``segment_count=9`` -> episode gets 9 shots;
* a 7 story + 2 review storyboard with 5 target sentences validates against
  the default ``2026-11`` rule set;
* a cut with 9 render clips yields a 2646-frame / 110.25s timeline;
* subtitles are generated from all 9 storyboard segments, offset onto the
  cut timeline and emitted as 25 cues spanning ``0 .. 110.25s``;
* assemble ``execute=false`` plans the same 2646 frames / 110.25s.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.auth import provision
from app.core.config import Settings
from app.main import create_app

BASE = "/api/v1"
SERIES = "ollie-e2e"
EP = "ollie-e2e-EP01"
FRAME = 294
TARGETS = [
    "Hello, Ollie!",
    "Let's count to five!",
    "One, two, three!",
    "Four, five, hooray!",
    "Great job today!",
]
TRANS = [
    "你好，奧利！",
    "我們來數到五！",
    "一、二、三！",
    "四、五，太棒了！",
    "今天做得真好！",
]
# Segments 1-7 are story beats; segments 8-9 repeat the 5 targets as review.
SEG_TARGETS = [
    [0, 1, 2],
    [3, 4, 0],
    [1, 2, 3],
    [4, 0, 1],
    [2, 3, 4],
    [0, 1, None],
    [2, 3, None],
    [0, 1, 2],
    [3, 4, 0],
]


def _storyboard() -> dict:
    segments = []
    for i, targets in enumerate(SEG_TARGETS):
        beats = []
        for j in range(3):
            start = j * FRAME // 3
            end = (j + 1) * FRAME // 3
            t = targets[j]
            has = t is not None
            beats.append(
                {
                    "order": j + 1,
                    "start_frame": start,
                    "end_frame": end,
                    "characters": ["Ollie"],
                    "action_camera_zh": (
                        f"第{i + 1}段第{j + 1}拍，Ollie 在教室裡自然地揮手與點頭，"
                        "中景固定鏡位，光線明亮。"
                    ),
                    "dialogue_en": TARGETS[t] if has else "",
                    "speaker": "Ollie" if has else None,
                    "translation_zh": TRANS[t] if has else "",
                }
            )
        segments.append(
            {"shot_id": f"{EP}-{i + 1:02d}", "order": i + 1, "beats": beats}
        )
    return {"target_sentences": TARGETS, "segments": segments}


def _provision(client: TestClient, agent: str, scopes: list[str]) -> str:
    holder: dict[str, str] = {}

    def deliver(token: str) -> None:
        holder["token"] = token

    with client.app.state.db.write() as db:
        provision(db, agent, scopes, deliver, [SERIES])
    return holder["token"]


def test_nine_segment_episode_timeline_subtitles_and_assemble_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_PROVIDER_AUTOREGISTER", "off")
    monkeypatch.setenv("TELA_GENERATION_WORKER", "0")
    monkeypatch.setenv("TELA_REVIEWS_AUTOMATION", "0")
    monkeypatch.setenv("TELA_GPU_HISTORY_INTERVAL_SEC", "0")
    monkeypatch.setenv("TELA_EVENT_CLEANUP_INTERVAL_SEC", "0")
    app = create_app(Settings(data_root=tmp_path))
    with TestClient(app) as client:
        producer = _provision(client, "e2e-producer", ["read", "produce"])
        headers = {"Authorization": "Bearer " + producer}

        series = client.post(
            f"{BASE}/series",
            headers=headers,
            json={
                "id": SERIES,
                "name": "Daily English with Ollie — 9 segment test",
                "width": 1376,
                "height": 768,
                "aspect": "16:9",
                "frame_count": FRAME,
                "fps": 24,
                "audio_policy": "native",
                "segment_count": 9,
                "characters": ["Ollie"],
            },
        )
        assert series.status_code == 201, series.text
        assert series.json()["segment_count"] == 9

        episode = client.post(
            f"{BASE}/series/{SERIES}/episodes",
            headers=headers,
            json={
                "id": EP,
                "number": 1,
                "title": "Full episode — 7 story + 2 review segments",
                "target_sentences": TARGETS,
            },
        )
        assert episode.status_code == 201, episode.text
        shots = episode.json()["shots"]
        assert len(shots) == 9

        script = _storyboard()
        validated = client.post(
            f"{BASE}/episodes/{EP}/script:validate",
            headers=headers,
            json={"script": script},
        )
        assert validated.status_code == 200, validated.text
        assert validated.json()["valid"] is True
        assert validated.json()["error_count"] == 0

        written = client.post(
            f"{BASE}/episodes/{EP}/storyboard",
            headers=headers,
            json={"expected_version": 0, "source": "manual", "script": script},
        )
        assert written.status_code == 201, written.text
        assert written.json()["version"] == 1
        assert len(written.json()["script"]["segments"]) == 9

        # Seed one render per shot; the timeline builder never decodes media.
        render_ids = [f"r_e2e_seg{i:02d}" for i in range(1, 10)]
        source = tmp_path / "ollie_loop.mp4"
        source.write_bytes(b"fake-mp4-placeholder")
        with client.app.state.db.write() as db:
            for i, rid in enumerate(render_ids, start=1):
                db.execute(
                    "INSERT OR REPLACE INTO render"
                    "(id,shot_id,version,path,status) VALUES(?,?,?,?,?)",
                    (rid, f"{EP}-{i:02d}", 1, str(source), "rendered"),
                )

        cut = client.post(
            f"{BASE}/episodes/{EP}/cuts",
            headers=headers,
            json={"render_ids": render_ids, "note": "9 segments"},
        )
        assert cut.status_code == 200, cut.text
        cut_body = cut.json()
        assert cut_body["version"] == 1
        assert len(cut_body["render_ids"]) == 9

        approved = client.post(
            f"{BASE}/cuts/{cut_body['id']}/approve",
            headers=headers,
            json={"expected_version": cut_body["version"]},
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "frozen"

        subtitles = client.post(
            f"{BASE}/episodes/{EP}/subtitles",
            headers=headers,
            json={
                "cut_id": cut_body["id"],
                "retime": True,
                "snap_to_frame": True,
                "target_sentences": TARGETS,
            },
        )
        assert subtitles.status_code == 200, subtitles.text
        sub = subtitles.json()
        assert sub["count"] == 25
        assert sub["total_duration_sec"] == 110.25
        assert sub["beats_origin"] == "storyboard"
        assert len(sub["target_indices"]) == 25
        cues = sub["cues"]
        assert cues[0]["start_sec"] == 0.0
        assert cues[-1]["end_sec"] == 110.25
        # Cue counts per segment follow the 3+3+3+3+3+2+2+3+3 dialogue layout.
        per_segment: dict[str, int] = {}
        for cue in cues:
            per_segment[cue["segment_id"]] = per_segment.get(cue["segment_id"], 0) + 1
        assert [per_segment[rid] for rid in render_ids] == [3, 3, 3, 3, 3, 2, 2, 3, 3]
        # Segment 2's first cue is offset onto the 110.25s cut timeline (>=12.25s).
        seg2_cues = [c for c in cues if c["segment_id"] == render_ids[1]]
        assert seg2_cues[0]["start_sec"] >= 12.25 - 1e-6
        assert seg2_cues[-1]["end_sec"] <= 2 * 12.25 + 1e-6
        assert sub["srt"]["size_bytes"] > 0 and sub["ass"]["size_bytes"] > 0

        plan = client.post(
            f"{BASE}/episodes/{EP}/assemble",
            headers=headers,
            json={"cut_id": cut_body["id"], "execute": False},
        )
        assert plan.status_code == 200, plan.text
        plan_body = plan.json()
        assert plan_body["executed"] is False
        assert plan_body["plan"]["expected_frames"] == 2646
        assert plan_body["plan"]["expected_duration_sec"] == 110.25
        assert len(plan_body["timeline"]["clips"]) == 9
        assert len(plan_body["placements"]) == 9
        assert plan_body["placements"][-1]["end_sec"] == 110.25
