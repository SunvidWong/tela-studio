"""Single-line dubbing rerun: TTS seed/voice override, stems/cues/SRT, idempotency."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from test_audio_api_support import (
    BASE,
    auth,
    create_voice,
    ctx,  # noqa: F401 (pytest fixture)
    event_types,
    events_of,
    headers,
    set_adapters,
)

from app.audio_api import AudioAdapters, FakeTTSProvider
from app.audio_api.adapters import TTSRequest, TTSResult
from app.audio_api.translation import TranslationRequest, TranslationResult
from app.core.errors import Error
from app.providers.base import Usage


def _body(voice_id: str, lines=None):
    return {
        "episode_id": "ep1",
        "script_version": 3,
        "target_language": "en",
        "voice_map": {"ollie": voice_id},
        "lines": lines
        if lines is not None
        else [
            {
                "start_frame": 0,
                "end_frame": 96,
                "text": "Hello Ollie.",
                "speaker": "ollie",
            },
            {
                "start_frame": 96,
                "end_frame": 192,
                "text": "Time for bed.",
                "speaker": "ollie",
            },
        ],
    }


class _RecordingTTS:
    """Real-ish TTS provider producing deterministic WAV-like bytes per request."""

    provider_id = "command-test-tts"
    model = "test-tts-v1"
    local = True

    def __init__(self, durations=None):
        self.requests: list[TTSRequest] = []
        self.durations = durations or {}
        self.calls = 0

    def synthesize(self, request: TTSRequest) -> TTSResult:
        self.calls += 1
        self.requests.append(request)
        duration = float(self.durations.get(request.text, 1.0))
        token = json.dumps(
            {
                "text": request.text,
                "voice_id": request.voice_id,
                "seed": request.seed,
                "call": self.calls,
            },
            sort_keys=True,
        ).encode("utf8")
        audio = b"RIFF" + token
        return TTSResult(
            provider=self.provider_id,
            model=self.model,
            model_snapshot=self.model,
            request_id=f"cmd-{self.calls:04d}",
            duration_sec=duration,
            audio=audio,
            usage=Usage(seconds=max(1, int(duration)), calls=1),
            metadata={
                "placeholder": False,
                "real": True,
                "adapter_mode": "command",
                "audio_format": "wav",
            },
        )


class _RealTranslator:
    provider_id = "test-translator"
    model = "test-translator-v1"
    local = True

    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = 0

    def translate(self, request: TranslationRequest) -> TranslationResult:
        self.calls += 1
        return TranslationResult(
            translations=tuple(self.mapping.get(t, "譯:" + t) for t in request.texts),
            provider=self.provider_id,
            model=self.model,
            model_snapshot=self.model,
            request_id=f"tr-{self.calls:04d}",
            usage=Usage(calls=1),
            metadata={
                "placeholder": False,
                "real": True,
                "adapter_mode": "test",
                "source_language": request.source_language,
                "target_language": request.target_language,
            },
        )


def test_dubbing_line_rerun_updates_metrics_stems_sidecar_and_is_idempotent(ctx):
    voice = create_voice(ctx, name="Ollie Voice")
    other = create_voice(ctx, name="Other Voice")
    recorded: list[TTSRequest] = []

    def duration(request: TTSRequest) -> float:
        recorded.append(request)
        return 2.0 if request.text == "Time for bed." else 1.0

    set_adapters(ctx, AudioAdapters(tts=FakeTTSProvider(durations=duration)))
    created = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=_body(voice["id"]),
        headers=headers(ctx, "producer", "dub-rerun-base"),
    )
    assert created.status_code == 201, created.text
    job = created.json()
    assert job["status"] == "succeeded"
    job_id = job["id"]
    assert job["version"] == 1
    assert [r["text"] for r in job["results"]] == ["Hello Ollie.", "Time for bed."]
    assert [r["final_duration_sec"] for r in job["results"]] == [1.0, 2.0]
    srt_path = Path(job["subtitles"]["srt_path"])
    srt_before = srt_path.read_text(encoding="utf8")
    assert "Hello Ollie." in srt_before and "Time for bed." in srt_before
    sidecar_path = Path(job["output"]["path"])
    asset_sha_before = job["output"]["sha256"]
    assert len(recorded) == 2

    # Rerun line 0 with a new text, seed and voice override.
    rerun = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun",
        json={
            "text": "Brand new line zero.",
            "seed": 777,
            "voice_id": other["id"],
            "expected_version": 1,
        },
        headers=headers(ctx, "producer", "rerun-1"),
    )
    assert rerun.status_code == 200, rerun.text
    body = rerun.json()
    assert body["event"] == "dubbing.line_reran"
    assert body["line_index"] == 0
    result = body["result"]
    assert result["index"] == 0
    assert result["text"] == "Brand new line zero."
    assert result["voice_id"] == other["id"]
    assert result["tts"]["seed"] == 777
    assert result["rerun_count"] == 1
    assert result["reruns"][0]["seed"] == 777
    assert result["reruns"][0]["voice_id"] == other["id"]
    assert result["reruns"][0]["previous_text"] == "Hello Ollie."
    updated_job = body["job"]
    assert updated_job["version"] == 2
    assert updated_job["status"] == "succeeded"
    assert [r["text"] for r in updated_job["results"]] == [
        "Brand new line zero.",
        "Time for bed.",
    ]
    assert updated_job["results"][1]["text"] == "Time for bed."
    assert len(recorded) == 3
    last_request = recorded[-1]
    assert last_request.text == "Brand new line zero."
    assert last_request.voice_id == other["id"]
    assert last_request.seed == 777
    assert last_request.index == 0
    assert last_request.language == "en"

    metrics = updated_job["metrics"]
    assert metrics["line_count"] == 2
    assert metrics["total_final_duration_sec"] == 3.0
    assert metrics["line_reruns"][-1]["line_index"] == 0
    assert metrics["line_reruns"][-1]["seed"] == 777
    assert metrics["subtitles"]["cues"][0]["text"] == "Brand new line zero."

    # Stems updated (line_00 duration/speaker/voice), line_01 untouched.
    stems = updated_job["stems"]
    line_stems = [s for s in stems if s.get("kind") == "dialogue" and "line_index" in s]
    assert line_stems[0]["line_index"] == 0
    assert line_stems[0]["voice_id"] == other["id"]
    assert line_stems[0]["duration_sec"] == 1.0
    assert line_stems[1]["duration_sec"] == 2.0
    assert line_stems[1]["voice_id"] == voice["id"]

    # SRT and cues are versioned (new path); the old artifact stays untouched.
    new_srt_path = Path(updated_job["subtitles"]["srt_path"])
    assert new_srt_path != srt_path
    assert srt_path.read_text(encoding="utf8") == srt_before
    srt_after = new_srt_path.read_text(encoding="utf8")
    assert "Brand new line zero." in srt_after
    assert "Hello Ollie." not in srt_after
    assert "Time for bed." in srt_after
    srt_sha = hashlib.sha256(new_srt_path.read_bytes()).hexdigest()
    assert updated_job["subtitles"]["srt_sha256"] == srt_sha
    assert updated_job["subtitles"]["srt_path"] == str(new_srt_path)

    # Sidecar JSON and output asset metadata/sha are refreshed.
    new_sidecar_path = Path(updated_job["output"]["path"])
    assert new_sidecar_path != sidecar_path
    assert sidecar_path.is_file()
    sidecar = json.loads(new_sidecar_path.read_text(encoding="utf8"))
    assert sidecar["lines"][0]["text"] == "Brand new line zero."
    assert sidecar["lines"][0]["tts"]["seed"] == 777
    assert sidecar["last_line_rerun"]["line_index"] == 0
    assert sidecar["last_line_rerun"]["seed"] == 777
    assert sidecar["subtitles"]["srt_sha256"] == srt_sha
    assert sidecar["artifacts"]["subtitles"]["sha256"] == srt_sha
    assert sidecar["artifacts"]["subtitles"]["path"] == str(new_srt_path)
    assert updated_job["output"]["sha256"] == hashlib.sha256(new_sidecar_path.read_bytes()).hexdigest()
    assert updated_job["output"]["sha256"] != asset_sha_before
    assert updated_job["output"]["voice_ids"] == sorted([other["id"], voice["id"]])
    assert updated_job["output"]["metadata"]["stems"][0]["voice_id"] == other["id"]

    # Events, provider calls and rerun audit trail.
    types = event_types(ctx)
    assert "dubbing.line_reran" in types
    reran_event = events_of(ctx, "dubbing.line_reran")[0]["payload"]
    assert reran_event["line_index"] == 0
    assert reran_event["seed"] == 777
    assert reran_event["voice_id"] == other["id"]
    assert reran_event["translated"] is False
    assert reran_event["job_status"] == "succeeded"
    assert reran_event["version"] == 2
    synth_events = [e["payload"] for e in events_of(ctx, "voice.synthesized")]
    assert synth_events[-1]["rerun"] is True
    assert synth_events[-1]["seed"] == 777
    with ctx.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT task, provider, model, episode_id FROM provider_call ORDER BY rowid"
        ).fetchall()
    assert [row["task"] for row in rows] == [
        "tts.synthesize",
        "tts.synthesize",
        "tts.synthesize",
    ]
    assert rows[-1]["episode_id"] == "ep1"

    # Idempotent replay returns the same response and never calls TTS again.
    replay = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun",
        json={
            "text": "Brand new line zero.",
            "seed": 777,
            "voice_id": other["id"],
            "expected_version": 1,
        },
        headers=headers(ctx, "producer", "rerun-1"),
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["result"]["text"] == "Brand new line zero."
    assert replay.json()["job"]["version"] == 2
    assert len(recorded) == 3
    conflict = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun",
        json={"text": "Different", "expected_version": 2},
        headers=headers(ctx, "producer", "rerun-1"),
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"


def test_dubbing_line_rerun_guards_translation_and_real_audio(ctx):
    voice = create_voice(ctx)
    draft = create_voice(ctx, name="Draft", consent_hash=None, consent_scope=[], expires_at=None)
    tts = _RecordingTTS(durations={"Hello Ollie.": 1.0, "Time for bed.": 2.0})
    translator = _RealTranslator({"Hello Ollie.": "你好 Ollie。"})
    set_adapters(ctx, AudioAdapters(tts=tts, translator=translator))
    created = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=_body(voice["id"]) | {"source_language": "en"},
        headers=auth(ctx, "producer"),
    )
    assert created.status_code == 201, created.text
    job = created.json()
    job_id = job["id"]
    assert job["status"] == "succeeded"
    assert job["results"][0]["audio"]["format"] == "wav"
    line0_path = Path(job["results"][0]["audio"]["path"])
    line0_bytes_before = line0_path.read_bytes()
    line0_sha_before = job["results"][0]["audio"]["sha256"]
    assert job["stems"][0]["status"] == "ready"
    assert job["stems"][0]["sha256"] == line0_sha_before

    # Re-translate the line from a new source text and override the voice.
    rerun = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun",
        json={
            "translate": True,
            "source_text": "Hello Ollie.",
            "seed": 42,
        },
        headers=headers(ctx, "producer", "rerun-tr-1"),
    )
    assert rerun.status_code == 200, rerun.text
    body = rerun.json()
    result = body["result"]
    assert result["text"] == "你好 Ollie。"
    assert result["source_text"] == "Hello Ollie."
    assert result["translated"] is True
    assert result["tts"]["seed"] == 42
    assert body["job"]["translated"] is False  # job-level flag preserved; line is translated
    assert body["rerun"]["translation"]["provider"] == "test-translator"
    # audio bytes & stem/sidecar sha updated; the old stem is retained
    new_line0_path = Path(result["audio"]["path"])
    assert new_line0_path != line0_path
    assert line0_path.read_bytes() == line0_bytes_before
    new_bytes = new_line0_path.read_bytes()
    assert new_bytes != line0_bytes_before
    payload = json.loads(new_bytes[4:].decode("utf8"))
    assert payload["text"] == "你好 Ollie。"
    assert payload["seed"] == 42
    assert body["job"]["stems"][0]["sha256"] == hashlib.sha256(new_bytes).hexdigest()
    assert body["job"]["results"][0]["audio"]["sha256"] == hashlib.sha256(new_bytes).hexdigest()
    with ctx.app.state.db.connect() as db:
        tasks = [
            row["task"]
            for row in db.execute(
                "SELECT task FROM provider_call ORDER BY rowid"
            ).fetchall()
        ]
    assert tasks[-2:] == ["dialogue.translate", "tts.synthesize"]

    # Idempotent replay must not call the translator/TTS again.
    translator_calls = translator.calls
    replay = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun",
        json={
            "translate": True,
            "source_text": "Hello Ollie.",
            "seed": 42,
        },
        headers=headers(ctx, "producer", "rerun-tr-1"),
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["job"]["version"] == body["job"]["version"]
    assert translator.calls == translator_calls

    # New text override without translation.
    override = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/1/rerun",
        json={"text": "Good night.", "seed": 0},
        headers=auth(ctx, "producer"),
    )
    assert override.status_code == 200, override.text
    assert override.json()["result"]["text"] == "Good night."
    assert override.json()["result"]["tts"]["seed"] == 0

    # A placeholder TTS result cannot overwrite the real audio stem.
    before_placeholder = ctx.client.get(
        BASE + f"/dubbing/jobs/{job_id}", headers=auth(ctx, "reader")
    ).json()
    set_adapters(
        ctx,
        AudioAdapters(tts=FakeTTSProvider(), translator=translator),
    )
    placeholder_rejected = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/1/rerun",
        json={"text": "Should not replace."},
        headers=auth(ctx, "producer"),
    )
    assert placeholder_rejected.status_code == 409, placeholder_rejected.text
    assert placeholder_rejected.json()["code"] == "rerun_placeholder_rejected"
    after_placeholder = ctx.client.get(
        BASE + f"/dubbing/jobs/{job_id}", headers=auth(ctx, "reader")
    ).json()
    assert after_placeholder["version"] == before_placeholder["version"]
    assert after_placeholder["results"][1]["text"] == "Good night."
    assert after_placeholder["results"][1]["audio"]["sha256"] == before_placeholder["results"][1]["audio"]["sha256"]

    # Guards: auth/scope, missing line, negative index, stale version, consent, state.
    assert (
        ctx.client.post(
            BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun", json={}
        ).status_code
        == 401
    )
    for role in ("reader", "voicer"):
        denied = ctx.client.post(
            BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun",
            json={},
            headers=auth(ctx, role),
        )
        assert denied.status_code == 403, (role, denied.text)
    missing_line = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/99/rerun",
        json={},
        headers=auth(ctx, "producer"),
    )
    assert missing_line.status_code == 404
    assert missing_line.json()["code"] == "line_not_found"
    bad_index = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/-1/rerun",
        json={},
        headers=auth(ctx, "producer"),
    )
    assert bad_index.status_code == 422
    stale = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun",
        json={"expected_version": 1},
        headers=auth(ctx, "producer"),
    )
    assert stale.status_code == 409 and stale.json()["code"] == "stale_version"
    no_consent = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun",
        json={"voice_id": draft["id"]},
        headers=auth(ctx, "producer"),
    )
    assert no_consent.status_code == 422
    assert no_consent.json()["code"] == "voice_consent_missing"
    unknown_voice = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun",
        json={"voice_id": "voice_missing"},
        headers=auth(ctx, "producer"),
    )
    assert unknown_voice.status_code == 404
    assert (
        ctx.client.post(
            BASE + "/dubbing/jobs/missing/lines/0/rerun",
            json={},
            headers=auth(ctx, "producer"),
        ).status_code
        == 404
    )
    with ctx.app.state.db.write() as db:
        db.execute(
            "UPDATE dubbing_job SET status='cancelled' WHERE id=?", (job_id,)
        )
    cancelled = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun",
        json={},
        headers=auth(ctx, "producer"),
    )
    assert cancelled.status_code == 409
    assert cancelled.json()["code"] == "invalid_state"


def test_dubbing_line_rerun_disk_failure_keeps_db_and_old_files(ctx, monkeypatch):
    from app.audio_api import routes_dubbing

    voice = create_voice(ctx)
    set_adapters(ctx, AudioAdapters(tts=_RecordingTTS(durations={"Hello Ollie.": 1.0})))
    created = ctx.client.post(
        BASE + "/dubbing/jobs",
        json=_body(voice["id"]),
        headers=auth(ctx, "producer"),
    )
    assert created.status_code == 201, created.text
    job = created.json()
    job_id = job["id"]
    old_line = Path(job["results"][0]["audio"]["path"])
    old_line_bytes = old_line.read_bytes()
    old_srt = Path(job["subtitles"]["srt_path"])
    old_srt_text = old_srt.read_text(encoding="utf8")
    old_sidecar = Path(job["output"]["path"])
    old_sidecar_text = old_sidecar.read_text(encoding="utf8")
    old_sha = job["output"]["sha256"]

    real_write = routes_dubbing.atomic_write_bytes

    def failing_write(root, path, data):
        if str(path).endswith(".json"):
            raise Error("disk_full", 503, detail="simulated sidecar write failure")
        return real_write(root, path, data)

    monkeypatch.setattr(routes_dubbing, "atomic_write_bytes", failing_write)
    failed = ctx.client.post(
        BASE + f"/dubbing/jobs/{job_id}/lines/0/rerun",
        json={"text": "Will fail.", "expected_version": 1},
        headers=auth(ctx, "producer"),
    )
    assert failed.status_code == 503, failed.text
    assert failed.json()["code"] == "disk_full"
    # DB rolled back; old files and pointers remain untouched/consistent.
    current = ctx.client.get(
        BASE + f"/dubbing/jobs/{job_id}", headers=auth(ctx, "reader")
    ).json()
    assert current["version"] == 1
    assert current["results"][0]["text"] == "Hello Ollie."
    assert current["results"][0]["audio"]["path"] == str(old_line)
    assert current["output"]["path"] == str(old_sidecar)
    assert current["output"]["sha256"] == old_sha
    assert current["subtitles"]["srt_path"] == str(old_srt)
    assert old_line.read_bytes() == old_line_bytes
    assert old_srt.read_text(encoding="utf8") == old_srt_text
    assert old_sidecar.read_text(encoding="utf8") == old_sidecar_text
