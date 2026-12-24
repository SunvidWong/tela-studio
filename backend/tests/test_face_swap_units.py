"""Unit tests for the CPU-testable parts of the video face swap pipeline."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from test_qa_support import FFPROBE_BIN, real_ffmpeg, run_ffmpeg

from app.face_api.comfyui import (
    REQUIRED_NODES,
    extract_output_files,
    extract_report_text,
    parse_face_resources,
    pick_video_output,
)
from app.face_api.cuts import detect_cuts, normalize_cuts, shots_from_cuts
from app.face_api.media import MediaTools, parse_probe, parse_psnr
from app.face_api.runner import CommandResult, MediaCommandError
from app.face_api.schemas import FaceSwapJobRequest
from app.face_api.service import resolve_params
from app.face_api.workflow import (
    DEFAULT_DENOISE,
    DEFAULT_MODELS,
    REPORT_NODE_ID,
    build_face_refine_workflow,
    parse_face_report,
    resolve_shot_params,
)


def object_info_payload(*, include_models: bool = True, include_nodes: bool = True) -> dict:
    info: dict = {}
    if include_nodes:
        for name in REQUIRED_NODES.values():
            info[name] = {"input": {"required": {}}}
    if include_models:
        info.setdefault("UNETLoader", {"input": {"required": {}}})["input"]["required"]["unet_name"] = [
            [DEFAULT_MODELS["unet"], "H3\\minimax_h3_fl2va_pruned_int8_convrot.safetensors"]
        ]
        info.setdefault("LoraLoaderModelOnly", {"input": {"required": {}}})["input"]["required"]["lora_name"] = [
            [DEFAULT_MODELS["lora"], "H3\\minimax_h3_character_swap_v1.1_ref2va_fro.safetensors"]
        ]
        info.setdefault("CLIPLoader", {"input": {"required": {}}})["input"]["required"]["clip_name"] = [
            [DEFAULT_MODELS["clip_name"], "qwen3vl_32b_minimax_h3_int8_convrot.safetensors"]
        ]
        info.setdefault("VAELoader", {"input": {"required": {}}})["input"]["required"]["vae_name"] = [
            [DEFAULT_MODELS["video_vae"], DEFAULT_MODELS["audio_vae"]]
        ]
        info.setdefault("H3FaceTrackCrop", {"input": {"required": {}}})["input"]["required"]["detector"] = [
            ["bbox\\face_yolov8m.pt", "face_yolov8m.pt"]
        ]
    return info


def test_shots_from_cuts_and_normalize():
    assert normalize_cuts([64, 12, 64, 0, -3]) == [12, 64]
    assert normalize_cuts([64, 105, 999], frame_count=105) == [64]
    assert shots_from_cuts([], 105) == [
        {"index": 0, "name": "shot_01", "start_frame": 0, "end_frame": 105, "frame_count": 105}
    ]
    shots = shots_from_cuts([64], 105)
    assert [(s["index"], s["start_frame"], s["end_frame"], s["frame_count"]) for s in shots] == [
        (0, 0, 64, 64),
        (1, 64, 105, 41),
    ]
    assert shots[1]["name"] == "shot_02"
    assert shots_from_cuts([], 0) == []


def test_detect_cuts_pyscenedetect_and_fallback(monkeypatch):
    class Runner:
        def __init__(self, result: CommandResult | Exception):
            self.result = result
            self.calls: list[list[str]] = []

        def run(self, argv, *, timeout=120.0):
            self.calls.append(argv)
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

    runner = Runner(CommandResult(0, json.dumps({"cuts": [64]}) + "\n", ""))
    cuts, method, warning = detect_cuts("/tmp/a.mp4", threshold=27.0, runner=runner, python_exe="/py")
    assert cuts == [64] and method == "pyscenedetect" and warning is None
    assert runner.calls and runner.calls[0][0] == "/py"

    failing = Runner(CommandResult(1, "", "ModuleNotFoundError: No module named 'scenedetect'"))
    cuts, method, warning = detect_cuts("/tmp/a.mp4", runner=failing, python_exe="/py")
    assert cuts == [] and method == "single_shot" and "PySceneDetect unavailable" in warning

    missing = Runner(MediaCommandError("command not found: /py"))
    cuts, method, warning = detect_cuts("/tmp/a.mp4", runner=missing, python_exe="/py")
    assert cuts == [] and method == "single_shot" and "unavailable" in warning

    bad = Runner(CommandResult(0, "not-json\n", ""))
    cuts, method, warning = detect_cuts("/tmp/a.mp4", runner=bad, python_exe="/py")
    assert cuts == [] and method == "single_shot" and "invalid" in warning


def test_parse_probe_and_psnr():
    payload = {
        "streams": [
            {
                "codec_type": "video",
                "width": 1376,
                "height": 768,
                "avg_frame_rate": "24/1",
                "r_frame_rate": "24/1",
                "nb_frames": "105",
                "codec_name": "h264",
            },
            {
                "codec_type": "audio",
                "codec_name": "aac",
                "channels": 2,
                "sample_rate": "48000",
                "duration": "4.450000",
            },
        ],
        "format": {"duration": "4.375"},
    }
    info = parse_probe(payload)
    assert info["width"] == 1376 and info["height"] == 768
    assert info["fps"] == 24.0 and info["frame_count"] == 105
    assert info["duration_ms"] == 4375.0
    assert info["video_duration_ms"] == 4375.0
    assert info["audio_duration_ms"] == 4450.0
    assert info["has_audio"] is True and info["audio_codec"] == "aac"
    # fallback frame count from duration * fps when nb_frames is missing
    payload["streams"][0].pop("nb_frames")
    info2 = parse_probe(payload)
    assert info2["frame_count"] == 105
    silent = parse_probe({"streams": [{"codec_type": "video", "width": 640, "height": 360, "r_frame_rate": "30000/1001"}]})
    assert silent["has_audio"] is False
    assert silent["audio_duration_ms"] is None
    assert abs(silent["fps"] - 29.97) < 0.01
    assert parse_psnr("[Parsed_psnr_0 @ 0x1] PSNR y:40.1 u:42.2 v:41.0 average:40.62 min:38.0 max:44.0") == 40.62
    assert parse_psnr("no psnr here") is None


def test_parse_face_report():
    report = (
        "subject: largest_face, locked on at frame 0 of 64\n"
        "faces: max 2 in one frame\n"
        "lost: 3 frame(s) held faces but none within reach (12-14)\n"
        "frames=64  face=61 (95%)  body-fallback=0  interpolated=3\n"
        "dropout runs: 1  longest=3 frames (0.1s at 24fps)\n"
    )
    parsed = parse_face_report(report)
    assert parsed["faces_max"] == 2
    assert parsed["found_frames"] == 61 and parsed["frames"] == 64
    assert parsed["face_found_pct"] == 95.3
    assert parsed["lost_frames"] == 3
    assert parsed["dropout_runs"] == 1 and parsed["longest_dropout_frames"] == 3
    assert parsed["has_faces"] is True
    assert parse_face_report("") == {}
    assert parse_face_report(["faces: max 1 in one frame", "frames=10  face=0 (0%)"])["has_faces"] is False
    # FaceRefine omits the "lost:" line when nothing was lost; lost_frames must
    # still be a real number (frames - found) instead of staying null.
    clean = parse_face_report(
        "subject: largest_face\nfaces: max 1 in one frame\nframes=64  face=64 (100%)  interpolated=0\n"
    )
    assert clean["lost_frames"] == 0 and clean["face_found_pct"] == 100.0
    partial = parse_face_report("faces: max 1 in one frame\nframes=64  face=60 (93.8%)  interpolated=4\n")
    assert partial["lost_frames"] == 4


def test_workflow_builder_refine_self_and_swap():
    base_params = resolve_params(
        FaceSwapJobRequest(
            source_video="asset_src",
            mode="refine",
            seed=42,
            shot_options=[{"shot": 1, "denoise": 0.3, "face_select": "centre_most", "face_select_index": 1}],
        )
    )
    shot0 = {"index": 0, "name": "shot_01", "start_frame": 0, "end_frame": 64, "frame_count": 64}
    shot1 = {"index": 1, "name": "shot_02", "start_frame": 64, "end_frame": 105, "frame_count": 41}
    wf, eff = build_face_refine_workflow(
        base_params,
        shot0,
        source_video_path="C:/data/src.mp4",
        reference_image_name=None,
        filename_prefix="Tela/faceswap/job1/shot_01",
        fps=24.0,
    )
    assert eff["ref_source"] == "self"
    assert eff["denoise"] == DEFAULT_DENOISE["refine"] == 0.18
    assert eff["seed"] == 42
    assert wf["3"]["class_type"] == "ImageFromBatch"
    assert wf["3"]["inputs"]["image"] == ["2", 0]
    assert wf["3"]["inputs"]["batch_index"] == 32
    assert wf["1"]["inputs"]["skip_first_frames"] == 0
    assert wf["1"]["inputs"]["frame_load_cap"] == 64
    assert wf["2"]["inputs"]["cut_detection"] == "none"
    assert wf["2"]["inputs"]["select"] == "largest_face"
    assert wf["4"]["inputs"]["ref_images.ref_image_0"] == ["3", 0]
    assert wf["4"]["inputs"]["width"] == ["2", 4] and wf["4"]["inputs"]["length"] == ["2", 6]
    assert wf["9"]["class_type"] == "LoraLoaderModelOnly"
    assert wf["11"]["inputs"]["model"] == ["9", 0]
    assert wf["12"]["inputs"]["denoise"] == 0.18 and wf["12"]["inputs"]["steps"] == 8
    assert wf["15"]["class_type"] == "SamplerCustomAdvanced"
    assert wf["17"]["inputs"]["paste_region"] == "face_only"
    assert wf["17"]["inputs"]["feather"] == 24 and wf["17"]["inputs"]["mask_dilation"] == 24
    assert wf["18"]["inputs"]["frame_rate"] == 24.0
    assert wf["18"]["inputs"]["audio"] == ["1", 2]
    assert wf[REPORT_NODE_ID] == {"class_type": "PreviewAny", "inputs": {"source": ["2", 3]}}

    wf1, eff1 = build_face_refine_workflow(
        base_params,
        shot1,
        source_video_path="C:/data/src.mp4",
        reference_image_name=None,
        filename_prefix="Tela/faceswap/job1/shot_02",
        fps=24.0,
    )
    assert wf1["1"]["inputs"]["skip_first_frames"] == 64
    assert wf1["1"]["inputs"]["frame_load_cap"] == 41
    assert eff1["denoise"] == 0.3
    assert eff1["face_select"] == "centre_most" and eff1["face_select_index"] == 1
    assert eff1["seed"] == 43

    swap_params = resolve_params(FaceSwapJobRequest(source_video="asset_src", mode="swap", reference_image="asset_ref"))
    wf2, eff2 = build_face_refine_workflow(
        swap_params,
        shot0,
        source_video_path="C:/data/src.mp4",
        reference_image_name="tela_faceswap/job1/ref.png",
        filename_prefix="Tela/faceswap/job1/shot_01",
        fps=23.976,
    )
    assert eff2["ref_source"] == "uploaded"
    assert eff2["denoise"] == DEFAULT_DENOISE["swap"] == 0.32
    assert wf2["3"] == {"class_type": "LoadImage", "inputs": {"image": "tela_faceswap/job1/ref.png"}}
    assert wf2["18"]["inputs"]["frame_rate"] == 23.976

    no_lora = resolve_params(FaceSwapJobRequest(source_video="asset_src", mode="refine", lora="off"))
    assert no_lora["lora"] is None
    wf3, _ = build_face_refine_workflow(
        no_lora, shot0, source_video_path="x.mp4", reference_image_name=None, filename_prefix="p", fps=24.0
    )
    assert "9" not in wf3 and wf3["11"]["inputs"]["model"] == ["8", 0]

    with pytest.raises(ValueError):
        build_face_refine_workflow(
            resolve_params(FaceSwapJobRequest(source_video="a", mode="swap", reference_image="r")),
            shot0,
            source_video_path="x.mp4",
            reference_image_name=None,
            filename_prefix="p",
            fps=24.0,
        )

    assert resolve_shot_params(base_params, shot0)["seed"] == 42


def test_swap_denoise_default_032_and_overrides():
    # Old requests that omit denoise pick up the new lower swap default.
    swap_default = resolve_params(
        FaceSwapJobRequest(source_video="asset_src", mode="swap", reference_image="asset_ref")
    )
    assert swap_default["denoise"] == 0.32
    refine_default = resolve_params(FaceSwapJobRequest(source_video="asset_src", mode="refine"))
    assert refine_default["denoise"] == 0.18
    explicit = resolve_params(
        FaceSwapJobRequest(
            source_video="asset_src",
            mode="swap",
            reference_image="asset_ref",
            denoise=0.4,
            shot_options=[{"shot": 1, "denoise": 0.34}],
        )
    )
    assert explicit["denoise"] == 0.4
    shot0 = {"index": 0, "start_frame": 0, "frame_count": 10}
    shot1 = {"index": 1, "start_frame": 10, "frame_count": 10}
    assert resolve_shot_params(explicit, shot0)["denoise"] == 0.4
    assert resolve_shot_params(explicit, shot1)["denoise"] == 0.34


def test_parse_face_resources_and_history_extraction():
    resources = parse_face_resources(object_info_payload())
    assert all(resources["nodes"].values())
    assert resources["missing_nodes"] == []
    defaults = resources["models"]["defaults"]
    assert all(entry["available"] for entry in defaults.values())
    assert resources["models"]["missing_defaults"] == []
    assert resources["models"]["unets"] == [
        "H3\\minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        DEFAULT_MODELS["unet"],
    ]
    assert resources["optional_nodes"]["h3_per_frame_denoise"] is False

    partial = parse_face_resources(object_info_payload(include_models=False, include_nodes=False))
    assert partial["missing_nodes"]
    assert all(not entry["available"] for entry in partial["models"]["defaults"].values())

    entry = {
        "outputs": {
            "20": {"text": ["faces: max 1 in one frame\nframes=64  face=64 (100%)"]},
            "18": {
                "gifs": [
                    {
                        "filename": "shot_01_00001_.mp4",
                        "subfolder": "Tela/faceswap/job1",
                        "type": "output",
                        "format": "video/h264-mp4",
                        "frame_rate": 24,
                    }
                ]
            },
            "1": {"images": [{"filename": "frame.png", "subfolder": "", "type": "temp"}]},
        }
    }
    files = extract_output_files(entry)
    assert [item["kind"] for item in files] == ["images", "gifs"]
    picked = pick_video_output(files)
    assert picked and picked["filename"] == "shot_01_00001_.mp4"
    assert pick_video_output([{"filename": "a.png", "kind": "images"}]) is None
    assert "faces: max 1" in extract_report_text(entry)
    assert extract_report_text({"outputs": {"20": {"text": ["hi"]}}}) == "hi"
    assert extract_report_text({"outputs": {}}) is None


def test_media_tools_with_fake_runner(tmp_path):
    class Runner:
        def __init__(self):
            self.calls: list[list[str]] = []

        def run(self, argv, *, timeout=120.0):
            self.calls.append(argv)
            if argv[0] == "ffprobe":
                return CommandResult(
                    0,
                    json.dumps(
                        {
                            "streams": [
                                {"codec_type": "video", "width": 640, "height": 360, "avg_frame_rate": "24/1", "nb_frames": "48"},
                            ],
                            "format": {"duration": "2.0"},
                        }
                    ),
                    "",
                )
            if "psnr" in " ".join(argv):
                return CommandResult(0, "", "[Parsed_psnr_0] PSNR y:38.0 u:40.0 v:39.0 average:38.44 min:30.0 max:45.0")
            return CommandResult(0, "", "")

    runner = Runner()
    tools = MediaTools(runner=runner, ffmpeg="ffmpeg", ffprobe="ffprobe")
    probe = tools.probe(tmp_path / "src.mp4")
    assert probe["has_audio"] is False and probe["frame_count"] == 48
    # ensure_audio adds a silent AAC track when the source has no audio stream
    out = tools.ensure_audio(tmp_path / "src.mp4", tmp_path, probe)
    assert out.endswith("source_with_silence.mp4")
    assert any("anullsrc=channel_layout=stereo:sample_rate=48000" in arg for arg in runner.calls[-1])
    with_audio = {**probe, "has_audio": True, "audio_codec": "aac"}
    assert tools.ensure_audio(tmp_path / "src.mp4", tmp_path, with_audio) == str(tmp_path / "src.mp4")

    shots = [tmp_path / "shot_01.mp4", tmp_path / "shot_02.mp4"]
    for shot in shots:
        shot.write_bytes(b"x")
    final = tools.assemble(shots, tmp_path / "src.mp4", tmp_path / "final.mp4", tmp_path, has_audio=True, source_audio_codec="aac")
    assert final == tmp_path / "final.mp4"
    concat_call = runner.calls[-2]
    assert concat_call[1:6] == ["-y", "-v", "error", "-f", "concat"] or "concat" in concat_call
    assert any("concat.txt" in arg for arg in concat_call)
    # The intermediate is mp4, not mkv: Matroska's 1 ms time base quantises
    # 24 fps timestamps and made avg_frame_rate drift to 17500/729.
    assert str(tmp_path / "assembled.mp4") in concat_call
    assert not any("assembled.mkv" in arg for arg in concat_call)
    mux_call = runner.calls[-1]
    assert "copy" in mux_call and "+faststart" in mux_call and "1:a:0" in mux_call
    # -shortest used to truncate ~0.1 s of the (slightly longer) source audio.
    assert "-shortest" not in mux_call
    # audio codec that mp4 cannot copy is re-encoded
    tools.assemble(shots, tmp_path / "src.mp4", tmp_path / "final2.mp4", tmp_path, has_audio=True, source_audio_codec="pcm_s16le")
    assert "aac" in runner.calls[-1]
    tools.assemble(shots, tmp_path / "src.mp4", tmp_path / "final3.mp4", tmp_path, has_audio=False)
    assert "-an" in runner.calls[-1]
    assert tools.measure_psnr(tmp_path / "src.mp4", tmp_path / "final.mp4", 0.0) == 38.44


def test_media_tools_face_qa_runner(monkeypatch, tmp_path):
    class Runner:
        def run(self, argv, *, timeout=120.0):
            assert argv[0] == "/py"
            assert "qa_video.py" in argv[1]
            return CommandResult(0, json.dumps({"frames_out": 105, "face_check": {"available": True}}) + "\n", "")

    monkeypatch.setenv("TELA_FACE_SWAP_PYTHON", "/py")
    tools = MediaTools(runner=Runner(), ffmpeg="ffmpeg", ffprobe="ffprobe")
    payload, reason = tools.run_face_qa(tmp_path / "a.mp4", tmp_path / "b.mp4", picks=[0, 52, 104])
    assert reason is None and payload["frames_out"] == 105

    class BadRunner:
        def run(self, argv, *, timeout=120.0):
            return CommandResult(2, "", "boom")

    bad = MediaTools(runner=BadRunner(), ffmpeg="ffmpeg", ffprobe="ffprobe")
    payload, reason = bad.run_face_qa(tmp_path / "a.mp4", tmp_path / "b.mp4", picks=[0])
    assert payload is None and "exit 2" in reason
    monkeypatch.delenv("TELA_FACE_SWAP_PYTHON", raising=False)
    payload, reason = tools.run_face_qa(tmp_path / "a.mp4", tmp_path / "b.mp4", picks=[0])
    assert payload is None and "not configured" in reason


def test_media_tools_score_identity_runner(monkeypatch, tmp_path):
    ref = tmp_path / "ref.png"
    out = tmp_path / "out.mp4"
    ref.write_bytes(b"png")
    out.write_bytes(b"mp4")

    class Runner:
        def __init__(self, result: CommandResult):
            self.result = result
            self.calls: list[list[str]] = []

        def run(self, argv, *, timeout=120.0):
            self.calls.append(argv)
            return self.result

    payload = {
        "available": True,
        "identity_model": "clip_vision",
        "method": "clip_vision_cosine",
        "identity_score": 0.83,
        "samples": 3,
    }
    runner = Runner(CommandResult(0, json.dumps(payload) + "\n", ""))
    monkeypatch.setenv("TELA_FACE_SWAP_PYTHON", "/py")
    monkeypatch.setenv("TELA_FACE_SWAP_DETECTOR_PATH", "/models/face_yolov8m.pt")
    monkeypatch.setenv("TELA_FACE_SWAP_CLIP_VISION_PATH", "/comfy/models/clip_vision/dino_v3_vit_h.safetensors")
    monkeypatch.setenv("TELA_FACE_SWAP_COMFYUI_ROOT", "/comfy")
    monkeypatch.setenv("TELA_FACE_SWAP_IDENTITY_DEVICE", "cpu")
    tools = MediaTools(runner=runner, ffmpeg="ffmpeg", ffprobe="ffprobe")
    scored, reason = tools.score_identity(ref, out, picks=[0, 52, 104], identity_model="clip_vision")
    assert reason is None and scored is not None and scored["identity_score"] == 0.83
    argv = runner.calls[-1]
    assert argv[0] == "/py" and "identity_score.py" in argv[1]
    assert "--reference" in argv and "--output" in argv and "--picks" in argv
    assert argv[argv.index("--picks") + 1] == "0,52,104"
    assert argv[argv.index("--model") + 1] == "clip_vision"
    assert argv[argv.index("--detector") + 1] == "/models/face_yolov8m.pt"
    assert argv[argv.index("--device") + 1] == "cpu"

    # Explicit skip payload -> clear reason, no exception.
    skipped = Runner(
        CommandResult(0, json.dumps({"available": False, "reason": "clip_vision model weights not found"}) + "\n", "")
    )
    tools_skip = MediaTools(runner=skipped, ffmpeg="ffmpeg", ffprobe="ffprobe")
    scored, reason = tools_skip.score_identity(ref, out, picks=[0])
    assert scored is None and reason == "clip_vision model weights not found"

    # Helper crash / missing Python env are non-blocking clear skips.
    failing = Runner(CommandResult(2, "", "boom"))
    tools_fail = MediaTools(runner=failing, ffmpeg="ffmpeg", ffprobe="ffprobe")
    scored, reason = tools_fail.score_identity(ref, out, picks=[0])
    assert scored is None and "exit 2" in reason
    monkeypatch.delenv("TELA_FACE_SWAP_PYTHON", raising=False)
    monkeypatch.delenv("TELA_FACE_SWAP_QA_PYTHON", raising=False)
    monkeypatch.delenv("TELA_FACE_SWAP_SCENEDETECT_PYTHON", raising=False)
    scored, reason = tools.score_identity(ref, out, picks=[0])
    assert scored is None and "not configured" in reason


def test_identity_score_helper_cosine_and_clear_skip(monkeypatch, tmp_path, capsys):
    script = Path(__file__).resolve().parents[1] / "app" / "face_api" / "worker" / "identity_score.py"
    spec = importlib.util.spec_from_file_location("face_identity_score_helper", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert module.cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert module.cosine_similarity([1.0], []) is None
    assert module.cosine_similarity([0.0, 0.0], [1.0, 0.0]) is None

    for name in (
        "TELA_FACE_SWAP_CLIP_VISION_PATH",
        "TELA_FACE_SWAP_COMFYUI_ROOT",
        "TELA_COMFYUI_ROOT",
    ):
        monkeypatch.delenv(name, raising=False)
    code = module.main(
        [
            "--reference",
            str(tmp_path / "ref.png"),
            "--output",
            str(tmp_path / "out.mp4"),
            "--model-path",
            str(tmp_path / "missing.safetensors"),
            "--comfyui-root",
            str(tmp_path / "no-comfyui"),
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["available"] is False
    assert "clip_vision model weights not found" in payload["reason"]


@real_ffmpeg
def test_assemble_keeps_24fps_and_full_audio_with_real_ffmpeg(tmp_path):
    """Regression: mkv intermediate + -shortest used to drift fps and cut audio."""

    assert FFPROBE_BIN
    # Source video: 48 frames @ 24 fps (2.0 s); audio: 2.10 s (slightly longer).
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=24:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(tmp_path / "video_only.mp4"),
        ]
    )
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=32000:duration=2.1",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            str(tmp_path / "audio_only.m4a"),
        ]
    )
    source = tmp_path / "source.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(tmp_path / "video_only.mp4"),
            "-i",
            str(tmp_path / "audio_only.m4a"),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c",
            "copy",
            str(source),
        ]
    )
    shots = []
    for name in ("shot_01.mp4", "shot_02.mp4"):
        shot = tmp_path / name
        run_ffmpeg(
            [
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=160x90:rate=24:duration=1",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                str(shot),
            ]
        )
        shots.append(shot)
    tools = MediaTools(ffmpeg="ffmpeg", ffprobe="ffprobe")
    source_probe = tools.probe(source)
    final = tools.assemble(
        shots,
        source,
        tmp_path / "final.mp4",
        tmp_path,
        has_audio=True,
        source_audio_codec="aac",
    )
    out_probe = tools.probe(final)
    assert out_probe["fps"] == 24.0
    assert out_probe["frame_count"] == 48
    assert out_probe["has_audio"] is True
    assert out_probe["audio_duration_ms"] >= source_probe["audio_duration_ms"] - 20.0
    assert out_probe["video_duration_ms"] == pytest.approx(source_probe["video_duration_ms"], abs=5.0)

    import subprocess

    raw = subprocess.run(
        [
            FFPROBE_BIN,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=r_frame_rate,avg_frame_rate,nb_frames",
            "-of",
            "json",
            str(final),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    stream = json.loads(raw.stdout)["streams"][0]
    assert stream["r_frame_rate"] == "24/1"
    assert stream["avg_frame_rate"] == "24/1"
    assert stream["nb_frames"] == "48"
