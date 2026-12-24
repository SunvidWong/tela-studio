"""Tests for backend.app.audio.qa (Q1a checks, fake probe, real ffmpeg)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.audio.qa import (  # noqa: E402
    AudioMeasurements,
    AudioQAError,
    CheckStatus,
    FfmpegAudioProbe,
    ProbeErrorInfo,
    SilenceSegment,
    check_audio_q1a,
)

FFMPEG_BIN = shutil.which("ffmpeg")
FFPROBE_BIN = shutil.which("ffprobe")
real_ffmpeg = pytest.mark.skipif(
    not (FFMPEG_BIN and FFPROBE_BIN),
    reason=(
        "real ffmpeg/ffprobe not available on this machine "
        f"(ffmpeg={FFMPEG_BIN!r}, ffprobe={FFPROBE_BIN!r}); "
        "fake-probe tests still cover parsing and Q1a logic"
    ),
)


class FakeProbe:
    def __init__(self, measurements: AudioMeasurements):
        self.measurements = measurements
        self.calls: list[str] = []

    def probe(self, path: str) -> AudioMeasurements:
        self.calls.append(path)
        return self.measurements


class RaisingProbe:
    def probe(self, path: str) -> AudioMeasurements:
        raise RuntimeError("probe exploded")


def _passing(**overrides) -> AudioMeasurements:
    values = {
        "path": "D:\\TelaStudio\\audio\\mix.wav",
        "duration_sec": 12.0,
        "integrated_lufs": -16.0,
        "true_peak_db": -1.5,
        "loudness_range_lu": 5.0,
        "max_volume_db": -2.0,
        "mean_volume_db": -20.0,
        "silence_segments": (),
        "silence_available": True,
        "clipping_samples": 0,
        "has_audio_stream": True,
        "sample_rate": 48000,
        "channels": 2,
        "errors": (),
    }
    values.update(overrides)
    return AudioMeasurements(**values)


def _statuses(report) -> dict[str, str]:
    return {result.name: result.status.value for result in report.results}


# ---------------------------------------------------------------------------
# Q1a pass/fail per item (fake probe)
# ---------------------------------------------------------------------------


def test_q1a_all_pass():
    probe = FakeProbe(_passing())
    report = check_audio_q1a("D:\\TelaStudio\\audio\\mix.wav", probe=probe)
    assert probe.calls == ["D:\\TelaStudio\\audio\\mix.wav"]
    assert report.status is CheckStatus.PASS
    assert report.passed is True
    assert report.has_failures is False
    assert report.needs_human_review is False
    assert _statuses(report) == {
        "audio_stream": "pass",
        "duration": "pass",
        "loudness_lufs": "pass",
        "true_peak": "pass",
        "silence": "pass",
        "clipping": "pass",
        "probe_health": "pass",
    }
    duration = report.by_name("duration")
    assert duration.measured == 12.0
    assert duration.threshold == {"min_sec": 0.01, "max_sec": 12.25}
    assert "duration" in duration.message
    lufs = report.by_name("loudness_lufs")
    assert lufs.threshold["target_lufs"] == -16.0
    assert lufs.threshold["tolerance_lu"] == 1.5
    payload = report.to_dict()
    assert payload["status"] == "pass"
    assert payload["measurements"]["integrated_lufs"] == -16.0
    assert payload["results"][0]["status"] == "pass"
    # Serialization stays JSON-compatible.
    json.dumps(payload, ensure_ascii=False)


def test_q1a_duration_limit_boundaries():
    # Exactly 12.25s (+ tiny probe rounding within tolerance) passes.
    report = check_audio_q1a("a.wav", probe=FakeProbe(_passing(duration_sec=12.25)))
    assert report.by_name("duration").status is CheckStatus.PASS

    report_tol = check_audio_q1a(
        "a.wav", probe=FakeProbe(_passing(duration_sec=12.2505))
    )
    assert report_tol.by_name("duration").status is CheckStatus.PASS

    report_over = check_audio_q1a("a.wav", probe=FakeProbe(_passing(duration_sec=12.3)))
    assert report_over.by_name("duration").status is CheckStatus.FAIL
    assert report_over.status is CheckStatus.FAIL
    assert report_over.passed is False
    assert report_over.has_failures is True
    assert "exceeds" in report_over.by_name("duration").message

    # Custom expected max duration (e.g., 30s music bed).
    report_music = check_audio_q1a(
        "music.wav",
        expected_max_duration=30.0,
        probe=FakeProbe(_passing(duration_sec=25.0)),
    )
    assert report_music.by_name("duration").status is CheckStatus.PASS

    # Too short.
    report_short = check_audio_q1a("a.wav", probe=FakeProbe(_passing(duration_sec=0.001)))
    assert report_short.by_name("duration").status is CheckStatus.FAIL


def test_q1a_loudness_lufs_tolerance():
    pass_edge = check_audio_q1a(
        "a.wav", probe=FakeProbe(_passing(integrated_lufs=-14.5))
    )
    assert pass_edge.by_name("loudness_lufs").status is CheckStatus.PASS

    fail_loud = check_audio_q1a(
        "a.wav", probe=FakeProbe(_passing(integrated_lufs=-13.5))
    )
    assert fail_loud.by_name("loudness_lufs").status is CheckStatus.FAIL
    assert "target" in fail_loud.by_name("loudness_lufs").message

    fail_quiet = check_audio_q1a(
        "a.wav", probe=FakeProbe(_passing(integrated_lufs=-18.0))
    )
    assert fail_quiet.by_name("loudness_lufs").status is CheckStatus.FAIL

    # Custom tighter target/tolerance.
    custom = check_audio_q1a(
        "a.wav",
        target_lufs=-14.0,
        lufs_tolerance=0.5,
        probe=FakeProbe(_passing(integrated_lufs=-14.4)),
    )
    assert custom.by_name("loudness_lufs").status is CheckStatus.PASS
    custom_fail = check_audio_q1a(
        "a.wav",
        target_lufs=-14.0,
        lufs_tolerance=0.5,
        probe=FakeProbe(_passing(integrated_lufs=-15.0)),
    )
    assert custom_fail.by_name("loudness_lufs").status is CheckStatus.FAIL


def test_q1a_true_peak_threshold():
    assert (
        check_audio_q1a("a.wav", probe=FakeProbe(_passing(true_peak_db=-1.0)))
        .by_name("true_peak")
        .status
        is CheckStatus.PASS
    )
    assert (
        check_audio_q1a("a.wav", probe=FakeProbe(_passing(true_peak_db=-0.99)))
        .by_name("true_peak")
        .status
        is CheckStatus.FAIL
    )
    assert (
        check_audio_q1a("a.wav", probe=FakeProbe(_passing(true_peak_db=0.5)))
        .by_name("true_peak")
        .status
        is CheckStatus.FAIL
    )
    custom = check_audio_q1a(
        "a.wav",
        max_true_peak_db=-2.0,
        probe=FakeProbe(_passing(true_peak_db=-1.5)),
    )
    assert custom.by_name("true_peak").status is CheckStatus.FAIL


def test_q1a_silence_segments():
    short = SilenceSegment(start_sec=3.0, end_sec=4.5, duration_sec=1.5)
    ok = check_audio_q1a("a.wav", probe=FakeProbe(_passing(silence_segments=(short,))))
    assert ok.by_name("silence").status is CheckStatus.PASS
    measured = ok.by_name("silence").measured
    assert measured["segment_count"] == 1
    assert measured["longest_sec"] == pytest.approx(1.5)
    assert measured["total_sec"] == pytest.approx(1.5)

    long_seg = SilenceSegment(start_sec=2.0, end_sec=4.5, duration_sec=2.5)
    fail_long = check_audio_q1a(
        "a.wav", probe=FakeProbe(_passing(silence_segments=(long_seg,)))
    )
    assert fail_long.by_name("silence").status is CheckStatus.FAIL
    assert "longest silence" in fail_long.by_name("silence").message

    # Individually OK but total exceeds 3s.
    two = (
        SilenceSegment(0.5, 2.1, 1.6),
        SilenceSegment(5.0, 6.6, 1.6),
    )
    fail_total = check_audio_q1a("a.wav", probe=FakeProbe(_passing(silence_segments=two)))
    assert fail_total.by_name("silence").status is CheckStatus.FAIL
    assert "total silence" in fail_total.by_name("silence").message

    # Exactly at threshold fails (>=).
    exact = SilenceSegment(0.0, 2.0, 2.0)
    assert (
        check_audio_q1a("a.wav", probe=FakeProbe(_passing(silence_segments=(exact,))))
        .by_name("silence")
        .status
        is CheckStatus.FAIL
    )

    # Custom thresholds and unavailable detection.
    custom = check_audio_q1a(
        "a.wav",
        max_silence_segment_sec=3.0,
        max_silence_total_sec=5.0,
        probe=FakeProbe(_passing(silence_segments=(long_seg,))),
    )
    assert custom.by_name("silence").status is CheckStatus.PASS
    unavailable = check_audio_q1a(
        "a.wav", probe=FakeProbe(_passing(silence_available=False))
    )
    assert unavailable.by_name("silence").status is CheckStatus.UNSURE
    assert unavailable.status is CheckStatus.UNSURE


def test_q1a_clipping_checks():
    ok = check_audio_q1a("a.wav", probe=FakeProbe(_passing(clipping_samples=0)))
    assert ok.by_name("clipping").status is CheckStatus.PASS

    clipped = check_audio_q1a(
        "a.wav", probe=FakeProbe(_passing(clipping_samples=120, max_volume_db=0.0))
    )
    assert clipped.by_name("clipping").status is CheckStatus.FAIL
    assert clipped.by_name("clipping").measured["clipping_samples"] == 120
    assert "120" in clipped.by_name("clipping").message

    # Threshold allows a small number of clipped samples.
    allowed = check_audio_q1a(
        "a.wav",
        clipping_threshold_samples=5,
        probe=FakeProbe(_passing(clipping_samples=5)),
    )
    assert allowed.by_name("clipping").status is CheckStatus.PASS
    over = check_audio_q1a(
        "a.wav",
        clipping_threshold_samples=5,
        probe=FakeProbe(_passing(clipping_samples=6)),
    )
    assert over.by_name("clipping").status is CheckStatus.FAIL

    unknown = check_audio_q1a("a.wav", probe=FakeProbe(_passing(clipping_samples=None)))
    assert unknown.by_name("clipping").status is CheckStatus.UNSURE


def test_q1a_missing_measurements_become_unsure_not_fail():
    probe = FakeProbe(
        _passing(
            duration_sec=None,
            integrated_lufs=None,
            true_peak_db=None,
            clipping_samples=None,
            silence_available=False,
            has_audio_stream=None,
        )
    )
    report = check_audio_q1a("a.wav", probe=probe)
    assert report.status is CheckStatus.UNSURE
    assert report.passed is False
    assert report.has_failures is False
    assert report.needs_human_review is True
    for name in (
        "audio_stream",
        "duration",
        "loudness_lufs",
        "true_peak",
        "silence",
        "clipping",
    ):
        assert report.by_name(name).status is CheckStatus.UNSURE


def test_q1a_no_audio_stream_fails_stream_check():
    report = check_audio_q1a(
        "a.wav",
        probe=FakeProbe(
            _passing(
                has_audio_stream=False,
                errors=(ProbeErrorInfo("no_audio_stream", "no audio"),),
            )
        ),
    )
    assert report.by_name("audio_stream").status is CheckStatus.FAIL
    assert report.by_name("probe_health").status is CheckStatus.UNSURE
    assert report.status is CheckStatus.FAIL


def test_q1a_probe_exception_is_structured_unsure():
    report = check_audio_q1a("a.wav", probe=RaisingProbe())
    assert report.status is CheckStatus.UNSURE
    assert report.probe_errors
    assert report.probe_errors[0].code == "probe_exception"
    assert "RuntimeError" in report.probe_errors[0].message
    assert report.by_name("probe_health").status is CheckStatus.UNSURE
    assert report.by_name("duration").status is CheckStatus.UNSURE


def test_q1a_input_validation():
    with pytest.raises(AudioQAError):
        check_audio_q1a("a.wav", expected_max_duration=0)
    with pytest.raises(AudioQAError):
        check_audio_q1a("a.wav", lufs_tolerance=-1)
    with pytest.raises(AudioQAError):
        check_audio_q1a("a.wav", max_true_peak_db=1.0)
    with pytest.raises(AudioQAError):
        check_audio_q1a("a.wav", clipping_threshold_samples=-1)
    with pytest.raises(AudioQAError):
        check_audio_q1a("a.wav", clipping_threshold_samples=True)  # type: ignore[arg-type]
    with pytest.raises(AudioQAError):
        check_audio_q1a("a.wav", max_silence_segment_sec=0)
    with pytest.raises(AudioQAError):
        check_audio_q1a("a.wav", probe=object())  # type: ignore[arg-type]

    class BadProbe:
        def probe(self, path):
            return {"not": "measurements"}

    with pytest.raises(AudioQAError):
        check_audio_q1a("a.wav", probe=BadProbe())


# ---------------------------------------------------------------------------
# FfmpegAudioProbe: parsing via injected runner, structured errors, timeouts
# ---------------------------------------------------------------------------


class FakeRunner:
    """Simulates ffprobe/ffmpeg outputs without launching a process."""

    def __init__(self, *, duration="12.25", loudnorm=None, silence="", volumedetect=""):
        self.calls: list[list[str]] = []
        self.duration = duration
        self.loudnorm = loudnorm
        self.silence = silence
        self.volumedetect = volumedetect

    def __call__(self, argv, *, capture_output, text, timeout):
        assert isinstance(argv, list)
        assert capture_output is True and text is True
        assert timeout > 0
        self.calls.append(list(argv))
        if argv[0] == "ffprobe":
            stdout = json.dumps(
                {
                    "streams": [
                        {
                            "codec_type": "audio",
                            "codec_name": "pcm_s16le",
                            "sample_rate": "48000",
                            "channels": 2,
                        }
                    ],
                    "format": {"duration": self.duration},
                }
            )
            return SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        af = argv[argv.index("-af") + 1] if "-af" in argv else ""
        if "loudnorm" in af:
            payload = self.loudnorm or {
                "input_i": "-16.40",
                "input_tp": "-1.30",
                "input_lra": "4.50",
                "input_thresh": "-26.40",
            }
            stderr = (
                "[Parsed_loudnorm_0 @ 0x1] \n"
                + json.dumps(payload)
                + "\n"
            )
            return SimpleNamespace(returncode=0, stdout="", stderr=stderr)
        if "silencedetect" in af:
            stderr = self.silence
            return SimpleNamespace(returncode=0, stdout="", stderr=stderr)
        if af == "volumedetect":
            stderr = self.volumedetect or (
                "[Parsed_volumedetect_0 @ 0x1] mean_volume: -21.0 dB\n"
                "[Parsed_volumedetect_0 @ 0x1] max_volume: -1.5 dB\n"
                "[Parsed_volumedetect_0 @ 0x1] histogram_2db: 1000\n"
            )
            return SimpleNamespace(returncode=0, stdout="", stderr=stderr)
        raise AssertionError(f"unexpected argv: {argv}")


def test_ffmpeg_probe_parses_injected_runner_output(tmp_path):
    audio = tmp_path / "配音 測試.wav"
    audio.write_bytes(b"RIFF")
    runner = FakeRunner(
        silence=(
            "[Parsed_silencedetect_0 @ 0x1] silence_start: 5\n"
            "[Parsed_silencedetect_0 @ 0x1] silence_end: 6.25 | silence_duration: 1.25\n"
        )
    )
    probe = FfmpegAudioProbe(ffmpeg="ffmpeg", ffprobe="ffprobe", runner=runner)
    measurements = probe.probe(str(audio))
    assert measurements.ok is True
    assert measurements.duration_sec == pytest.approx(12.25)
    assert measurements.has_audio_stream is True
    assert measurements.sample_rate == 48000
    assert measurements.channels == 2
    assert measurements.integrated_lufs == pytest.approx(-16.4)
    assert measurements.true_peak_db == pytest.approx(-1.3)
    assert measurements.loudness_range_lu == pytest.approx(4.5)
    assert measurements.max_volume_db == pytest.approx(-1.5)
    assert measurements.mean_volume_db == pytest.approx(-21.0)
    assert measurements.clipping_samples == 0
    assert measurements.silence_available is True
    assert len(measurements.silence_segments) == 1
    seg = measurements.silence_segments[0]
    assert seg.start_sec == pytest.approx(5.0)
    assert seg.end_sec == pytest.approx(6.25)
    assert seg.duration_sec == pytest.approx(1.25)
    # Every command was an argv list with the audio path as a single item.
    assert len(runner.calls) == 4
    for call in runner.calls:
        assert isinstance(call, list)
        assert all(isinstance(arg, str) for arg in call)
        assert call[-1] == "-" or call[0] == "ffprobe"
    assert str(audio) in runner.calls[0]

    report = check_audio_q1a(str(audio), probe=probe)
    assert report.by_name("duration").status is CheckStatus.PASS
    assert report.by_name("loudness_lufs").status is CheckStatus.PASS
    assert report.by_name("true_peak").status is CheckStatus.PASS
    assert report.by_name("silence").status is CheckStatus.PASS  # 1.25s < 2s
    assert report.by_name("clipping").status is CheckStatus.PASS
    assert report.status is CheckStatus.PASS


def test_ffmpeg_probe_parses_clipping_histogram_and_silence_at_eof(tmp_path):
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"RIFF")
    runner = FakeRunner(
        duration="2.0",
        silence="[silencedetect] silence_start: 1.5\n",
        volumedetect=(
            "mean_volume: -0.5 dB\n"
            "max_volume: 0.0 dB\n"
            "histogram_0db: 1234\n"
        ),
        loudnorm={
            "input_i": "-1.20",
            "input_tp": "0.10",
            "input_lra": "0.00",
            "input_thresh": "-11.20",
        },
    )
    probe = FfmpegAudioProbe(runner=runner)
    measurements = probe.probe(str(audio))
    assert measurements.clipping_samples == 1234
    assert measurements.max_volume_db == pytest.approx(0.0)
    # Silence without silence_end is closed at the file duration.
    assert len(measurements.silence_segments) == 1
    assert measurements.silence_segments[0].start_sec == pytest.approx(1.5)
    assert measurements.silence_segments[0].end_sec == pytest.approx(2.0)
    assert measurements.silence_segments[0].duration_sec == pytest.approx(0.5)
    report = check_audio_q1a(str(audio), probe=probe)
    assert report.by_name("clipping").status is CheckStatus.FAIL
    assert report.by_name("loudness_lufs").status is CheckStatus.FAIL
    assert report.by_name("true_peak").status is CheckStatus.FAIL
    # 0.5s silence is under the 2s segment threshold -> passes silence check.
    assert report.by_name("silence").status is CheckStatus.PASS


def test_ffmpeg_probe_handles_command_failure_and_parse_errors(tmp_path):
    audio = tmp_path / "broken.wav"
    audio.write_bytes(b"RIFF")

    def failing_runner(argv, *, capture_output, text, timeout):
        if argv[0] == "ffprobe":
            return SimpleNamespace(returncode=0, stdout="not json", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="decode failed")

    probe = FfmpegAudioProbe(runner=failing_runner)
    measurements = probe.probe(str(audio))
    codes = [err.code for err in measurements.errors]
    assert "ffprobe_parse_error" in codes
    assert "command_failed" in codes
    assert measurements.silence_available is False
    report = check_audio_q1a(str(audio), probe=probe)
    assert report.status is CheckStatus.UNSURE
    assert report.by_name("probe_health").status is CheckStatus.UNSURE


def test_ffmpeg_probe_timeout_is_structured(tmp_path):
    audio = tmp_path / "slow.wav"
    audio.write_bytes(b"RIFF")

    def timeout_runner(argv, *, capture_output, text, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)

    probe = FfmpegAudioProbe(runner=timeout_runner, timeout_sec=0.01)
    measurements = probe.probe(str(audio))
    assert any(err.code == "timeout" for err in measurements.errors)
    assert measurements.silence_available is False
    report = check_audio_q1a(str(audio), probe=probe)
    assert report.status is CheckStatus.UNSURE
    assert report.by_name("probe_health").status is CheckStatus.UNSURE


def test_ffmpeg_probe_missing_tools_returns_structured_error(tmp_path):
    audio = tmp_path / "x.wav"
    audio.write_bytes(b"RIFF")
    probe = FfmpegAudioProbe(
        ffmpeg="tela-definitely-missing-ffmpeg-xyz",
        ffprobe="tela-definitely-missing-ffprobe-xyz",
    )
    measurements = probe.probe(str(audio))
    codes = [err.code for err in measurements.errors]
    assert "ffprobe_missing" in codes
    assert "ffmpeg_missing" in codes
    assert measurements.silence_available is False
    report = check_audio_q1a(str(audio), probe=probe)
    assert report.status is CheckStatus.UNSURE
    assert report.has_failures is False
    assert report.passed is False
    assert report.probe_errors


def test_ffmpeg_probe_invalid_and_missing_files(tmp_path):
    probe = FfmpegAudioProbe()
    invalid = probe.probe("bad\x00path.wav")
    assert invalid.errors[0].code == "invalid_path"
    assert invalid.silence_available is False
    missing = probe.probe(str(tmp_path / "does-not-exist.wav"))
    assert missing.errors[0].code == "file_not_found"
    report = check_audio_q1a(str(tmp_path / "does-not-exist.wav"), probe=probe)
    assert report.status is CheckStatus.UNSURE


def test_ffmpeg_probe_constructor_validation():
    with pytest.raises(AudioQAError):
        FfmpegAudioProbe(timeout_sec=0)
    with pytest.raises(AudioQAError):
        FfmpegAudioProbe(timeout_sec=True)  # type: ignore[arg-type]
    with pytest.raises(AudioQAError):
        FfmpegAudioProbe(silence_threshold_db=10.0)
    with pytest.raises(AudioQAError):
        FfmpegAudioProbe(silence_min_sec=0)


# ---------------------------------------------------------------------------
# Real ffmpeg tests on small generated WAVs (skipped when ffmpeg missing)
# ---------------------------------------------------------------------------


def _run_ffmpeg(args: list[str]) -> None:
    result = subprocess.run(
        [FFMPEG_BIN, "-hide_banner", "-loglevel", "error", *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, f"ffmpeg failed: {result.stderr}"


@real_ffmpeg
def test_real_ffmpeg_probe_on_normalized_tone(tmp_path):
    audio = tmp_path / "配音 測試 normal.wav"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2:sample_rate=48000",
            "-af",
            "loudnorm=I=-16:TP=-1:LRA=11",
            "-c:a",
            "pcm_s16le",
            str(audio),
            "-y",
        ]
    )
    assert audio.is_file()
    probe = FfmpegAudioProbe()
    measurements = probe.probe(str(audio))
    assert measurements.ok, measurements.errors
    assert measurements.has_audio_stream is True
    assert measurements.duration_sec == pytest.approx(2.0, abs=0.05)
    assert measurements.integrated_lufs is not None
    assert measurements.integrated_lufs == pytest.approx(-16.0, abs=1.5)
    assert measurements.true_peak_db is not None
    assert measurements.true_peak_db <= -1.0
    assert measurements.silence_available is True
    assert measurements.clipping_samples == 0

    report = check_audio_q1a(str(audio), expected_max_duration=2.5, probe=probe)
    statuses = _statuses(report)
    assert statuses["audio_stream"] == "pass"
    assert statuses["duration"] == "pass"
    assert statuses["loudness_lufs"] == "pass"
    assert statuses["true_peak"] == "pass"
    assert statuses["silence"] == "pass"
    assert statuses["clipping"] == "pass"
    assert statuses["probe_health"] == "pass"
    assert report.passed is True


@real_ffmpeg
def test_real_ffmpeg_probe_on_silence(tmp_path):
    audio = tmp_path / "silence.wav"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono",
            "-t",
            "2.5",
            "-c:a",
            "pcm_s16le",
            str(audio),
            "-y",
        ]
    )
    probe = FfmpegAudioProbe()
    measurements = probe.probe(str(audio))
    assert measurements.has_audio_stream is True
    assert measurements.duration_sec == pytest.approx(2.5, abs=0.05)
    assert measurements.silence_available is True
    assert measurements.silence_segments
    assert measurements.silence_segments[0].duration_sec > 2.0
    report = check_audio_q1a(str(audio), expected_max_duration=3.0, probe=probe)
    assert report.by_name("silence").status is CheckStatus.FAIL
    assert report.by_name("audio_stream").status is CheckStatus.PASS
    assert report.by_name("duration").status is CheckStatus.PASS
    assert report.by_name("probe_health").status is CheckStatus.PASS


@real_ffmpeg
def test_real_ffmpeg_probe_on_clipped_audio(tmp_path):
    audio = tmp_path / "clipped.wav"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1:sample_rate=48000",
            "-af",
            "volume=20",
            "-c:a",
            "pcm_s16le",
            str(audio),
            "-y",
        ]
    )
    probe = FfmpegAudioProbe()
    measurements = probe.probe(str(audio))
    assert measurements.clipping_samples is not None
    assert measurements.clipping_samples > 0
    assert measurements.true_peak_db is not None
    assert measurements.true_peak_db > -1.0
    report = check_audio_q1a(str(audio), expected_max_duration=2.0, probe=probe)
    assert report.by_name("clipping").status is CheckStatus.FAIL
    assert report.by_name("true_peak").status is CheckStatus.FAIL
    assert report.by_name("loudness_lufs").status is CheckStatus.FAIL
    assert report.status is CheckStatus.FAIL


@real_ffmpeg
def test_real_ffmpeg_probe_too_long_duration(tmp_path):
    audio = tmp_path / "long.wav"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.5:sample_rate=48000",
            "-af",
            "loudnorm=I=-16:TP=-1:LRA=11",
            "-c:a",
            "pcm_s16le",
            str(audio),
            "-y",
        ]
    )
    probe = FfmpegAudioProbe()
    report = check_audio_q1a(str(audio), expected_max_duration=1.0, probe=probe)
    assert report.by_name("duration").status is CheckStatus.FAIL
    assert report.by_name("probe_health").status is CheckStatus.PASS
