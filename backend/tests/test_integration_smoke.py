"""Cross-module W1 integration smoke test.

Exercises the real public surfaces of the four merged W1 modules in one
minimal, deterministic mock flow:

1. **core** — FastAPI app, SQLite migrations, prompt-task claim (lease +
   Idempotency-Key), prompt submission and the SSE event log.
2. **providers** — ``FakeProvider`` through ``ProviderRouter`` with the
   atomic ledger (price/preauthorize/settle).
3. **audio** — audio policy / tracks contract, sentence windows from the
   core storyboard, dubbing fit, 12.25s clip limit and mix plan, mapped to
   the engine's ``--audio`` mode.
4. **engine/jobs** — ``MockEngine`` render driven by ``JobQueue`` +
   ``Scheduler`` with a fake GPU lease client, using a SQLite file shared
   with the core database (``job_queue`` vs core ``job`` tables must coexist).

Finally the job outcome is written to the core event table and read back
through ``GET /api/v1/events`` (SSE) so the cross-module wiring is verified
end to end at the contract level.  REST routes for providers/engines/audio
are *not* assumed to exist yet; see the W1 integration report for the list
of unwired surfaces.
"""

from __future__ import annotations

import json

import pytest

from app.audio import contracts as audio_contracts
from app.audio.dubbing import (
    FitStatus,
    check_clip_hard_limit,
    external_audio_arg,
    fit_dubbing_line,
    should_replace_audio,
)
from app.audio.mix import build_mix_plan
from app.audio.timeline import sentence_windows
from app.core import events
from app.core.models import AudioPolicy as CoreAudioPolicy
from app.engine.base import AudioMode, RenderSpec
from app.engine.mock import MockEngine
from app.jobs.gpu import FakeGpuLeaseClient
from app.jobs.models import JobState
from app.jobs.queue import JobQueue, QueuePolicy
from app.jobs.scheduler import Scheduler, SchedulerConfig
from app.jobs.sqlite_store import SqliteJobStore
from app.providers.base import ModelResponse, Usage
from app.providers.fake import FakeProvider
from app.providers.ledger import InMemoryLedger, Price
from app.providers.router import ProviderRouter
from app.providers.routing import SeriesPolicy, Target, TaskRoute

BASE = "/api/v1"
STORYBOARD = {
    "beats": [
        {"start_frame": 0, "end_frame": 147, "text": "Hello Ollie, let us begin."},
        {"start_frame": 147, "end_frame": 294, "text": "Great work today!"},
    ]
}


def _seed_storyboard(client):
    with client.app.state.db.write() as db:
        db.execute(
            "UPDATE shot SET storyboard_json=? WHERE id='s'",
            (json.dumps(STORYBOARD),),
        )
        policy = db.execute("SELECT audio_policy FROM series WHERE id='a'").fetchone()[
            0
        ]
    return policy


def _sse_events(response):
    """Parse ``data:`` frames from an SSE response body."""
    items, ids = [], []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            items.append(json.loads(line[len("data: ") :]))
        elif line.startswith("id: "):
            ids.append(int(line[len("id: ") :]))
    return items, ids


def test_core_app_health_after_merges(client):
    assert client.get(BASE + "/health").json() == {"status": "ok"}
    assert client.get(BASE + "/system/host").status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_mock_pipeline_core_providers_audio_engine(client, tmp_path):
    assert _seed_storyboard(client) == "native"

    # -- 1. core: claim a prompt task with an Idempotency-Key (lease) -----
    claim_headers = {"Idempotency-Key": "it-claim-1"}
    claim_resp = client.post(BASE + "/prompt-tasks/p/claim", headers=claim_headers)
    assert claim_resp.status_code == 200
    claim = claim_resp.json()
    assert claim["expected_version"] == 1
    assert {"lease_token", "expires_at", "nonce", "signature"} <= set(claim)
    # Replay with the same key returns the original lease, not a new one.
    assert (
        client.post(BASE + "/prompt-tasks/p/claim", headers=claim_headers).json()
        == claim
    )

    # -- 2. providers: generate the prompt through the fake model ----------
    engine_events: list[dict] = []
    provider = FakeProvider(
        "local",
        ["qwen-fake"],
        text="a fox runs through snow",
        usage=Usage(input_tokens=8, output_tokens=24, calls=1),
    )
    ledger = InMemoryLedger()
    price = Price(input_token=1, output_token=2, call=5)
    router = ProviderRouter(
        {"local": provider},
        {"prompt.write": TaskRoute((Target("local", "qwen-fake", price=price),))},
        ledger,
        event_sink=engine_events.append,
    )
    result = router.call(
        "prompt.write",
        [{"role": "user", "content": "Write the H3 prompt for shot s"}],
        {"text"},
        SeriesPolicy(),
        episode="e",
        estimate=Usage(input_tokens=8, output_tokens=24, calls=1),
    )
    assert isinstance(result, ModelResponse)
    assert result.provider_id == "local" and result.model == "qwen-fake"
    assert provider.calls == 1
    records = ledger.records()
    assert len(records) == 1
    assert records[0]["status"] == "ok"
    assert records[0]["data_types_sent"] == '["text"]'
    assert records[0]["model_snapshot"] == "qwen-fake"
    assert ledger.usage(episode="e") == 8 * 1 + 24 * 2 + 1 * 5
    assert engine_events == []

    # -- 3. core: submit the provider prompt with lease/provenance --------
    submission = {
        "lease_token": claim["lease_token"],
        "expected_version": claim["expected_version"],
        "source": "h3-prompt-writing",
        "skill_version": "2026-11",
        "nonce": claim["nonce"],
        "signature": claim["signature"],
        "prompt": result.text,
        "provider": result.provider_id,
        "model": result.model,
    }
    submit_headers = {"Idempotency-Key": "it-submit-1"}
    submitted = client.put(
        BASE + "/prompt-tasks/p", json=submission, headers=submit_headers
    )
    assert submitted.status_code == 200, submitted.text
    task = submitted.json()
    assert task["status"] == "submitted"
    assert task["prompt"] == result.text
    # The REST schema exposes the task summary; provenance is stored in SQLite.
    with client.app.state.db.connect() as db:
        stored = dict(
            db.execute(
                "SELECT provider, model, author_agent, source FROM prompt_task WHERE id='p'"
            ).fetchone()
        )
    assert stored == {
        "provider": "local",
        "model": "qwen-fake",
        "author_agent": "writer",
        "source": "h3-prompt-writing",
    }
    # Same key + same content replays the original response.
    assert (
        client.put(
            BASE + "/prompt-tasks/p", json=submission, headers=submit_headers
        ).json()
        == task
    )

    # -- 4. audio: policy/tracks/dubbing from the core storyboard ----------
    assert {p.value for p in audio_contracts.AudioPolicy} == {
        p.value for p in CoreAudioPolicy
    }
    audio_policy = audio_contracts.AudioPolicy.parse("native")
    tela_args = external_audio_arg(audio_policy)
    assert tela_args == ["--audio", "generate"]
    # The engine's AudioMode accepts the tela --audio token directly.
    audio_mode = AudioMode(tela_args[1])
    assert audio_mode is AudioMode.GENERATE

    windows = sentence_windows(STORYBOARD["beats"], fps=24, max_frames=294)
    assert [w.duration_sec for w in windows] == [6.125, 6.125]
    assert sum(w.duration_sec for w in windows) == pytest.approx(12.25)
    for window in windows:
        limit = check_clip_hard_limit(window.duration_sec)
        assert limit.ok and limit.overflow_sec == 0
        fit = fit_dubbing_line(window.text or "line", window.duration_sec, 6.4)
        assert fit.status is FitStatus.OK_STRETCH
        assert fit.never_exceeds_clip
    assert not should_replace_audio(["whisper mismatch"], retries=0)
    assert should_replace_audio(["whisper mismatch"], retries=2)

    native_path = str(tmp_path / "audio" / "clip-03.wav")
    music_path = str(tmp_path / "audio" / "music-01.wav")
    tracks = audio_contracts.EpisodeTracks(
        [
            audio_contracts.TrackRef("native", "clip-03", 1, path=native_path),
            audio_contracts.TrackRef("music", "music-01", 2, path=music_path),
        ]
    )
    mix_out = tmp_path / "audio" / "mix.wav"
    plan = build_mix_plan(
        tracks,
        str(mix_out),
        stems_dir=str(tmp_path / "audio" / "stems"),
        audio_policy=audio_policy,
        allowed_roots=[str(tmp_path)],
    )
    command = plan.mix_command()
    assert command[0] == "ffmpeg" and str(mix_out) in command
    assert "loudnorm" in " ".join(command)
    assert json.loads(json.dumps(plan.to_dict()))["output_path"] == str(mix_out)
    bumped = tracks.with_track(
        audio_contracts.TrackRef("music", "music-01", 3, path=music_path)
    )
    assert bumped.is_stale(tracks)

    # -- 5. engine/jobs: render the submitted prompt with MockEngine ------
    settings = client.app.state.settings
    store = SqliteJobStore(settings.db_path)
    try:
        queue = JobQueue(store, QueuePolicy(aging_interval=0, backoff_base=1))
        spec = RenderSpec(
            prompt=task["prompt"],
            seed=11,
            frames=294,
            fps=24,
            audio=audio_mode,
            checkpoint="fast-h3",
            output_name="shot-03",
            output_dir=str(tmp_path / "renders"),
        )
        job, created = queue.submit(
            {"spec": spec.to_dict(), "engine": "mock"},
            idempotency_key="render:" + task["id"],
            vram_mb=8960,
            group_key=spec.group_key,
        )
        assert created and job.idempotency_key == "render:p"
        again, created_again = queue.submit(
            {"spec": spec.to_dict(), "engine": "mock"},
            idempotency_key="render:" + task["id"],
            vram_mb=8960,
            group_key=spec.group_key,
        )
        assert not created_again and again.id == job.id

        mock = MockEngine()
        gpu = FakeGpuLeaseClient()
        scheduler = Scheduler(
            queue,
            {"mock": mock},
            output_dir=tmp_path / "renders",
            gpu=gpu,
            config=SchedulerConfig(poll_interval=0.01, heartbeat_interval=0.05),
            worker_id="it-worker",
        )
        outcome = scheduler.run_once()
        assert outcome is not None and outcome.state == "succeeded"
        assert outcome.job.state is JobState.SUCCEEDED
        assert outcome.job.result["frames"] == 294
        assert outcome.job.result["audio_present"] is True
        assert mock.render_calls == 1
        assert gpu.active() == []  # lease released in Scheduler.run_once
        assert scheduler.run_once() is None

        sidecar_path = tmp_path / "renders" / "shot-03.json"
        video_path = tmp_path / "renders" / "shot-03.mp4"
        assert video_path.is_file() and sidecar_path.is_file()
        sidecar = json.loads(sidecar_path.read_text(encoding="utf8"))
        assert sidecar["complete"] is True
        assert sidecar["audio"] == "generate"
        assert (sidecar["frames"], sidecar["fps"]) == (294, 24)
        assert sidecar["duration"] == pytest.approx(12.25)
        assert sidecar["spec"]["prompt"] == task["prompt"]
    finally:
        store.close()

    # -- 6. core events: publish job outcome and replay over SSE ----------
    with client.app.state.db.write() as db:
        events.append(
            db,
            "job.succeeded",
            job.id,
            {
                "engine": "mock",
                "frames": outcome.job.result["frames"],
                "output": str(video_path),
            },
            "a",
        )
    stream = client.get(BASE + "/events?since=0")
    assert stream.status_code == 200
    assert stream.headers["content-type"].startswith("text/event-stream")
    items, ids = _sse_events(stream)
    kinds = [item["type"] for item in items]
    assert kinds == ["prompt_task.claimed", "prompt_task.submitted", "job.succeeded"]
    assert items[-1]["target"] == job.id
    assert items[-1]["payload"]["frames"] == 294
    assert ids == sorted(ids) and ids == [item["cursor"] for item in items]

    # Cursor replay: a new event is only returned when since advances.
    with client.app.state.db.write() as db:
        events.append(db, "job.finished", job.id, {"state": "succeeded"}, "a")
    tail = client.get(
        BASE + "/events",
        params={"since": ids[-1]},
        headers={"Last-Event-ID": str(ids[-1])},
    )
    tail_items, _ = _sse_events(tail)
    assert [item["type"] for item in tail_items] == ["job.finished"]
    assert tail_items[0]["cursor"] == ids[-1] + 1


def test_audio_policy_mapping_to_engine_modes(tmp_path):
    # Every series audio_policy maps to a concrete engine AudioMode and tela
    # --audio argv; external_dub needs the forced dub path.
    assert external_audio_arg("native") == ["--audio", "generate"]
    assert external_audio_arg("native_music_off") == ["--audio", "generate"]
    dub_path = str(tmp_path / "dub.wav")
    assert external_audio_arg("external_dub", dub_path) == ["--audio", dub_path]

    native_spec = RenderSpec(prompt="p", audio=AudioMode.GENERATE)
    assert native_spec.audio is AudioMode.GENERATE
    dub_spec = RenderSpec(prompt="p", audio=AudioMode.PATH, audio_path=dub_path)
    assert dub_spec.audio is AudioMode.PATH and dub_spec.audio_path == dub_path
    with pytest.raises(ValueError):
        RenderSpec(prompt="p", audio=AudioMode.PATH)
