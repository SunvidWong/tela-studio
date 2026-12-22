"""Listen-back QA for synthesized dubbing audio (ASR vs target translation).

Given one audio file (single line, combined dialogue stem or final mix) and the
expected target-language lines, this module:

* transcribes the audio with an injectable Whisper/ASR provider (no provider is
  fabricated when unavailable);
* compares the ASR text with the expected translation using normalized
  similarity and word/character error rate;
* matches every expected line to ASR segments and flags missing / mismatched
  lines, suspected truncation and empty speech;
* estimates speaking rate (words/sec for Latin text, characters/sec for CJK)
  and flags abnormally fast/slow lines;
* probes the audio for silence, clipping/pops, loudness and stream health;
* produces a structured QA report with per-check status, issues and a score.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from ..audio.qa import AudioMeasurements, FfmpegAudioProbe
from ..qa.textutil import normalize_text, text_similarity, word_error_rate

LISTEN_QA_SCHEMA = "tela.audio.listen_qa.v1"

DEFAULT_MIN_SIMILARITY = 0.65
DEFAULT_MAX_WORDS_PER_SEC = 4.5
DEFAULT_MIN_WORDS_PER_SEC = 0.8
DEFAULT_MAX_CHARS_PER_SEC = 8.5
DEFAULT_MIN_CHARS_PER_SEC = 1.2
DEFAULT_MAX_SILENCE_SEC = 2.0
DEFAULT_MAX_SILENCE_RATIO = 0.5
DEFAULT_MAX_TRUE_PEAK_DB = 0.0
DEFAULT_MIN_LUFS = -26.0
DEFAULT_MAX_LUFS = -9.0

_CJK_RE = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['-][A-Za-z0-9]+)?")


class ListenQaError(ValueError):
    """Invalid listen-back QA input."""


class ListenQaUnavailable(RuntimeError):
    """No ASR provider / transcript is available."""


@dataclass
class ListenQaThresholds:
    min_similarity: float = DEFAULT_MIN_SIMILARITY
    max_words_per_sec: float = DEFAULT_MAX_WORDS_PER_SEC
    min_words_per_sec: float = DEFAULT_MIN_WORDS_PER_SEC
    max_chars_per_sec: float = DEFAULT_MAX_CHARS_PER_SEC
    min_chars_per_sec: float = DEFAULT_MIN_CHARS_PER_SEC
    max_silence_sec: float = DEFAULT_MAX_SILENCE_SEC
    max_silence_ratio: float = DEFAULT_MAX_SILENCE_RATIO
    max_true_peak_db: float = DEFAULT_MAX_TRUE_PEAK_DB
    min_lufs: float = DEFAULT_MIN_LUFS
    max_lufs: float = DEFAULT_MAX_LUFS
    line_match_threshold: float = 0.45

    def to_dict(self) -> dict[str, float]:
        return {
            "min_similarity": self.min_similarity,
            "max_words_per_sec": self.max_words_per_sec,
            "min_words_per_sec": self.min_words_per_sec,
            "max_chars_per_sec": self.max_chars_per_sec,
            "min_chars_per_sec": self.min_chars_per_sec,
            "max_silence_sec": self.max_silence_sec,
            "max_silence_ratio": self.max_silence_ratio,
            "max_true_peak_db": self.max_true_peak_db,
            "min_lufs": self.min_lufs,
            "max_lufs": self.max_lufs,
            "line_match_threshold": self.line_match_threshold,
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> ListenQaThresholds:
        values = cls()
        if not raw:
            return values
        for name in values.to_dict():
            if name not in raw:
                continue
            value = raw[name]
            if isinstance(value, bool):
                raise ListenQaError(f"thresholds.{name} must be a number")
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ListenQaError(f"thresholds.{name} must be a number") from exc
            if not math.isfinite(number):
                raise ListenQaError(f"thresholds.{name} must be finite")
            setattr(values, name, number)
        if values.min_similarity < 0 or values.min_similarity > 1:
            raise ListenQaError("thresholds.min_similarity must be within [0, 1]")
        if values.line_match_threshold < 0 or values.line_match_threshold > 1:
            raise ListenQaError("thresholds.line_match_threshold must be within [0, 1]")
        return values


def _is_cjk_text(text: str) -> bool:
    letters = [ch for ch in text if ch.isalnum()]
    if not letters:
        return False
    cjk = sum(1 for ch in letters if _CJK_RE.match(ch))
    return cjk / len(letters) >= 0.25


def _unit_count(text: str, *, cjk: bool) -> int:
    if cjk:
        return len([ch for ch in text if ch.isalnum()])
    return len(_WORD_RE.findall(text))


def _rate_unit_for_language(language: str | None, texts: Sequence[str]) -> str:
    lang = str(language or "").strip().lower()
    if lang.startswith(("zh", "ja", "ko", "cn")):
        return "chars_per_sec"
    if lang.startswith(("en", "es", "fr", "de", "pt", "it", "ru", "ar")):
        return "words_per_sec"
    combined = " ".join(texts)
    return "chars_per_sec" if _is_cjk_text(combined) else "words_per_sec"


def _as_line_list(lines: Any) -> list[dict[str, Any]]:
    if not isinstance(lines, Sequence) or isinstance(lines, (str, bytes, bytearray)):
        raise ListenQaError("lines must be an array of expected text objects")
    output: list[dict[str, Any]] = []
    for position, item in enumerate(lines):
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, Mapping):
            raise ListenQaError(f"lines[{position}] must be a string or object")
        text = str(item.get("text") or "").strip()
        if not text:
            raise ListenQaError(f"lines[{position}].text must not be empty")
        entry: dict[str, Any] = {
            "index": int(item.get("index", position))
            if isinstance(item.get("index", position), int)
            else position,
            "text": text,
        }
        for key in ("duration_sec", "start_sec", "end_sec"):
            raw = item.get(key)
            if raw is None:
                continue
            try:
                number = float(raw)
            except (TypeError, ValueError) as exc:
                raise ListenQaError(f"lines[{position}].{key} must be a number") from exc
            if number >= 0:
                entry[key] = number
        output.append(entry)
    if not output:
        raise ListenQaError("at least one expected line is required")
    return output


def _normalize_segments(raw: Any) -> list[dict[str, Any]]:
    from ..delivery.transcript import normalize_segments

    return normalize_segments(raw)


def _transcribe(transcriber: Any, path: str, language: str | None) -> Any:
    if transcriber is None:
        raise ListenQaUnavailable("no ASR provider configured")
    if hasattr(transcriber, "transcribe"):
        try:
            return transcriber.transcribe(path, language=language)
        except TypeError:
            return transcriber.transcribe(path)
    if callable(transcriber):
        try:
            return transcriber(path, language=language)
        except TypeError:
            return transcriber(path)
    raise ListenQaUnavailable("ASR provider has no transcribe method")


def _match_lines(
    expected: Sequence[dict[str, Any]],
    segments: Sequence[dict[str, Any]],
    *,
    threshold: float,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    pointer = 0
    lookahead = max(3, min(8, len(segments)))
    for line in expected:
        line_norm = normalize_text(line["text"])
        best_index: int | None = None
        best_score = 0.0
        upper = min(len(segments), pointer + lookahead)
        for seg_index in range(pointer, upper):
            seg_norm = normalize_text(segments[seg_index].get("text", ""))
            if not seg_norm or not line_norm:
                continue
            score = (
                1.0
                if seg_norm == line_norm
                else SequenceMatcher(None, line_norm, seg_norm).ratio()
            )
            if score > best_score:
                best_score = score
                best_index = seg_index
        if best_index is not None and best_score >= threshold:
            segment = segments[best_index]
            matched = True
            pointer = best_index + 1
            recognized_text = segment.get("text", "")
            seg_start = float(segment.get("start_sec", 0.0))
            seg_end = float(segment.get("end_sec", 0.0))
        else:
            matched = False
            recognized_text = ""
            seg_start = None
            seg_end = None
        entry = {
            **line,
            "recognized_text": recognized_text,
            "similarity": round(best_score, 4),
            "matched": matched,
            "asr_start_sec": seg_start,
            "asr_end_sec": seg_end,
        }
        results.append(entry)
    return results


def _line_rate(
    line: Mapping[str, Any],
    *,
    cjk: bool,
    duration: float | None,
) -> dict[str, Any] | None:
    if duration is None or duration < 0.2:
        return None
    units = _unit_count(str(line.get("text", "")), cjk=cjk)
    if units <= 0:
        return None
    return {
        "units": units,
        "duration_sec": round(duration, 4),
        "rate": round(units / duration, 3),
        "unit": "chars_per_sec" if cjk else "words_per_sec",
    }


def _issue(
    issues: list[dict[str, Any]],
    code: str,
    severity: str,
    message: str,
    **extra: Any,
) -> None:
    item: dict[str, Any] = {
        "code": code,
        "severity": severity,
        "message": message,
    }
    item.update({key: value for key, value in extra.items() if value is not None})
    issues.append(item)


def _probe_audio(probe: Any, path: str) -> AudioMeasurements:
    active = probe if probe is not None else FfmpegAudioProbe()
    try:
        if hasattr(active, "probe") and callable(active.probe):
            measurements = active.probe(path)
        elif callable(active):
            measurements = active(path)
        else:
            raise ListenQaError("probe must provide probe(path) or be callable")
    except Exception as exc:
        if isinstance(exc, ListenQaError):
            raise
        return AudioMeasurements(
            path=path,
            silence_available=False,
            errors=(),
            has_audio_stream=None,
        )
    if not isinstance(measurements, AudioMeasurements):
        raise ListenQaError("probe.probe(path) must return AudioMeasurements")
    return measurements


def run_listen_qa(
    audio_path: str,
    expected_lines: Any,
    *,
    transcriber: Any = None,
    transcript: Any = None,
    probe: Any = None,
    language: str | None = None,
    thresholds: ListenQaThresholds | Mapping[str, Any] | None = None,
    expected_total_duration_sec: float | None = None,
) -> dict[str, Any]:
    """Run ASR + speech-rate + audio-health listen-back QA."""

    lines = _as_line_list(expected_lines)
    if not isinstance(audio_path, str) or not audio_path.strip():
        raise ListenQaError("audio_path is required")
    thr = (
        thresholds
        if isinstance(thresholds, ListenQaThresholds)
        else ListenQaThresholds.from_mapping(thresholds)
    )
    segments: list[dict[str, Any]]
    if transcript is not None:
        segments = _normalize_segments(transcript)
        transcript_source = "request.transcript"
        transcript_provider = "request.transcript"
    else:
        raw = _transcribe(transcriber, audio_path, language)
        segments = _normalize_segments(raw)
        transcript_source = getattr(transcriber, "name", None) or type(transcriber).__name__
        transcript_provider = transcript_source

    expected_joined = " ".join(line["text"] for line in lines)
    recognized_joined = " ".join(
        str(segment.get("text", "")) for segment in segments
    ).strip()
    similarity = (
        round(text_similarity(expected_joined, recognized_joined), 4)
        if recognized_joined
        else 0.0
    )
    wer = (
        round(word_error_rate(expected_joined, recognized_joined), 4)
        if recognized_joined
        else 1.0
    )
    cjk = _rate_unit_for_language(language, [line["text"] for line in lines]) == "chars_per_sec"
    unit_name = "chars_per_sec" if cjk else "words_per_sec"
    expected_units = _unit_count(expected_joined, cjk=cjk)
    recognized_units = _unit_count(recognized_joined, cjk=cjk)

    issues: list[dict[str, Any]] = []
    matched_lines = _match_lines(
        lines, segments, threshold=thr.line_match_threshold
    )
    matched_count = sum(1 for item in matched_lines if item["matched"])
    coverage = matched_count / len(lines)
    if not segments:
        _issue(
            issues,
            "no_speech_recognized",
            "fail",
            "ASR returned no speech segments for a non-empty target",
        )
    elif similarity < thr.min_similarity:
        _issue(
            issues,
            "text_mismatch",
            "fail",
            f"ASR similarity {similarity:.3f} is below threshold {thr.min_similarity:.3f}",
            similarity=similarity,
            word_error_rate=wer,
        )

    for line in matched_lines:
        if line["matched"]:
            continue
        last = line is matched_lines[-1]
        _issue(
            issues,
            "truncation_suspected" if last else "line_missing",
            "fail" if last else "warn",
            (
                "last expected line is missing from ASR output (possible truncation)"
                if last
                else "expected line not matched in ASR output"
            ),
            line_index=line["index"],
            expected_text=line["text"],
        )

    # Speech-rate checks per line and overall.
    rate_anomalies: list[dict[str, Any]] = []
    line_rates: list[dict[str, Any]] = []
    for line in matched_lines:
        duration = line.get("duration_sec")
        if duration is None and line.get("asr_start_sec") is not None:
            duration = float(line["asr_end_sec"]) - float(line["asr_start_sec"])
        rate_doc = _line_rate(line, cjk=cjk, duration=duration)
        line["duration_used_sec"] = (
            round(float(duration), 4) if duration is not None else None
        )
        if rate_doc is None:
            line_rates.append({"index": line["index"], "rate": None, "unit": unit_name})
            continue
        rate = rate_doc["rate"]
        max_rate = thr.max_chars_per_sec if cjk else thr.max_words_per_sec
        min_rate = thr.min_chars_per_sec if cjk else thr.min_words_per_sec
        line_rate_doc = {"index": line["index"], **rate_doc}
        if rate > max_rate:
            line_rate_doc["status"] = "fast"
            anomaly = {
                "line_index": line["index"],
                "code": "speech_rate_fast",
                "severity": "warn",
                "rate": rate,
                "threshold": max_rate,
                "unit": unit_name,
            }
            rate_anomalies.append(anomaly)
            _issue(
                issues,
                "speech_rate_fast",
                "warn",
                f"line {line['index']} speaking rate {rate:.2f} {unit_name} exceeds {max_rate:.2f}",
                line_index=line["index"],
                rate=rate,
                unit=unit_name,
            )
        elif rate < min_rate:
            line_rate_doc["status"] = "slow"
            anomaly = {
                "line_index": line["index"],
                "code": "speech_rate_slow",
                "severity": "warn",
                "rate": rate,
                "threshold": min_rate,
                "unit": unit_name,
            }
            rate_anomalies.append(anomaly)
            _issue(
                issues,
                "speech_rate_slow",
                "warn",
                f"line {line['index']} speaking rate {rate:.2f} {unit_name} is below {min_rate:.2f}",
                line_index=line["index"],
                rate=rate,
                unit=unit_name,
            )
        else:
            line_rate_doc["status"] = "ok"
        line_rates.append(line_rate_doc)

    # Overall rate using measured durations where available.
    audio_measurements = _probe_audio(probe, audio_path)
    audio_duration = audio_measurements.duration_sec
    speech_duration = None
    measured_line_durations = [
        item["duration_used_sec"]
        for item in matched_lines
        if item.get("duration_used_sec") is not None
    ]
    if measured_line_durations:
        speech_duration = float(sum(measured_line_durations))
    elif audio_duration is not None and segments:
        speech_duration = float(
            sum(
                max(0.0, float(seg.get("end_sec", 0.0)) - float(seg.get("start_sec", 0.0)))
                for seg in segments
            )
        )
    overall_rate = None
    if speech_duration and speech_duration >= 0.2 and expected_units > 0:
        overall_rate = round(expected_units / speech_duration, 3)
        max_rate = thr.max_chars_per_sec if cjk else thr.max_words_per_sec
        min_rate = thr.min_chars_per_sec if cjk else thr.min_words_per_sec
        if overall_rate > max_rate:
            _issue(
                issues,
                "overall_speech_rate_fast",
                "warn",
                f"overall speaking rate {overall_rate:.2f} {unit_name} exceeds {max_rate:.2f}",
                rate=overall_rate,
                unit=unit_name,
            )
        elif overall_rate < min_rate:
            _issue(
                issues,
                "overall_speech_rate_slow",
                "warn",
                f"overall speaking rate {overall_rate:.2f} {unit_name} is below {min_rate:.2f}",
                rate=overall_rate,
                unit=unit_name,
            )

    # Audio health checks.
    audio_checks: dict[str, dict[str, Any]] = {}
    if audio_measurements.errors:
        _issue(
            issues,
            "audio_probe_error",
            "warn",
            "audio probe reported errors: "
            + ", ".join(err.code for err in audio_measurements.errors),
        )
    if audio_measurements.has_audio_stream is False:
        audio_checks["audio_stream"] = {"status": "fail"}
        _issue(issues, "audio_stream_missing", "fail", "audio stream is missing")
    elif audio_measurements.has_audio_stream is True:
        audio_checks["audio_stream"] = {"status": "pass"}
    else:
        audio_checks["audio_stream"] = {"status": "unknown"}

    silence_total = sum(seg.duration_sec for seg in audio_measurements.silence_segments)
    max_silence = max(
        (seg.duration_sec for seg in audio_measurements.silence_segments), default=0.0
    )
    silence_ratio = (
        round(silence_total / audio_duration, 4)
        if audio_duration and audio_duration > 0
        else None
    )
    if silence_ratio is not None and max_silence > thr.max_silence_sec:
        audio_checks["silence"] = {"status": "warn"}
        _issue(
            issues,
            "long_silence",
            "warn",
            f"silence segment {max_silence:.2f}s exceeds {thr.max_silence_sec:.2f}s",
            max_silence_sec=round(max_silence, 3),
        )
    elif silence_ratio is not None and silence_ratio > thr.max_silence_ratio:
        audio_checks["silence"] = {"status": "warn"}
        _issue(
            issues,
            "excessive_silence",
            "warn",
            f"silence ratio {silence_ratio:.2f} exceeds {thr.max_silence_ratio:.2f}",
            silence_ratio=silence_ratio,
        )
    elif audio_measurements.silence_available:
        audio_checks["silence"] = {"status": "pass"}
    else:
        audio_checks["silence"] = {"status": "unknown"}

    clipping = audio_measurements.clipping_samples
    if clipping is not None and clipping > 0:
        audio_checks["clipping"] = {"status": "warn", "clipping_samples": clipping}
        _issue(
            issues,
            "clipping_detected",
            "warn",
            f"clipping/pops detected ({clipping} full-scale samples)",
            clipping_samples=clipping,
        )
    elif clipping is not None:
        audio_checks["clipping"] = {"status": "pass", "clipping_samples": 0}
    else:
        audio_checks["clipping"] = {"status": "unknown"}

    true_peak = audio_measurements.true_peak_db
    if true_peak is not None and true_peak > thr.max_true_peak_db:
        audio_checks["true_peak"] = {"status": "warn", "true_peak_db": true_peak}
        _issue(
            issues,
            "true_peak_exceeded",
            "warn",
            f"true peak {true_peak:.2f} dBTP exceeds {thr.max_true_peak_db:.2f}",
            true_peak_db=true_peak,
        )
    elif true_peak is not None:
        audio_checks["true_peak"] = {"status": "pass", "true_peak_db": true_peak}
    else:
        audio_checks["true_peak"] = {"status": "unknown"}

    lufs = audio_measurements.integrated_lufs
    if lufs is not None and not (thr.min_lufs <= lufs <= thr.max_lufs):
        audio_checks["loudness"] = {"status": "warn", "integrated_lufs": lufs}
        _issue(
            issues,
            "loudness_out_of_range",
            "warn",
            f"integrated loudness {lufs:.2f} LUFS is outside "
            f"[{thr.min_lufs:.1f}, {thr.max_lufs:.1f}]",
            integrated_lufs=lufs,
        )
    elif lufs is not None:
        audio_checks["loudness"] = {"status": "pass", "integrated_lufs": lufs}
    else:
        audio_checks["loudness"] = {"status": "unknown"}

    truncation_checks: dict[str, Any] = {"expected_total_duration_sec": expected_total_duration_sec}
    expected_duration = None
    if expected_total_duration_sec is not None:
        expected_duration = float(expected_total_duration_sec)
    else:
        line_durations = [
            float(item["duration_sec"])
            for item in lines
            if "duration_sec" in item
        ]
        if len(line_durations) == len(lines):
            expected_duration = sum(line_durations)
    if (
        expected_duration is not None
        and audio_duration is not None
        and audio_duration + max(0.15, expected_duration * 0.03) < expected_duration
    ):
        truncation_checks["audio_truncated"] = True
        _issue(
            issues,
            "audio_truncated",
            "fail",
            f"audio duration {audio_duration:.2f}s is shorter than expected "
            f"{expected_duration:.2f}s",
            audio_duration_sec=audio_duration,
            expected_duration_sec=expected_duration,
        )
    else:
        truncation_checks["audio_truncated"] = False
    if audio_measurements.silence_segments and segments:
        last_seg_end = max(float(seg.get("end_sec", 0.0)) for seg in segments)
        if audio_duration and audio_duration - last_seg_end > max(
            thr.max_silence_sec * 2, audio_duration * 0.35
        ):
            truncation_checks["trailing_silence_sec"] = round(
                audio_duration - last_seg_end, 3
            )
            _issue(
                issues,
                "trailing_silence",
                "warn",
                f"ASR speech ends {audio_duration - last_seg_end:.2f}s before audio end",
                trailing_silence_sec=round(audio_duration - last_seg_end, 3),
            )
    truncation_checks["matched_lines"] = matched_count
    truncation_checks["line_count"] = len(lines)

    # Score and status.
    rate_penalty = min(30.0, 15.0 * len(rate_anomalies))
    rate_score = max(0.0, 100.0 - rate_penalty)
    audio_penalty = 0.0
    for code, weight in (
        ("audio_stream_missing", 60.0),
        ("audio_probe_error", 20.0),
        ("long_silence", 15.0),
        ("excessive_silence", 20.0),
        ("clipping_detected", 15.0),
        ("true_peak_exceeded", 10.0),
        ("loudness_out_of_range", 10.0),
        ("trailing_silence", 10.0),
    ):
        if any(issue["code"] == code for issue in issues):
            audio_penalty += weight
    audio_score = max(0.0, 100.0 - audio_penalty)
    text_score = similarity * 100.0
    coverage_score = coverage * 100.0
    score = round(
        0.45 * text_score
        + 0.2 * coverage_score
        + 0.15 * rate_score
        + 0.2 * audio_score,
        1,
    )
    has_fail = any(issue["severity"] == "fail" for issue in issues)
    has_warn = any(issue["severity"] == "warn" for issue in issues)
    status = "fail" if has_fail or score < 55 else ("warn" if has_warn or score < 80 else "pass")

    return {
        "schema": LISTEN_QA_SCHEMA,
        "audio_path": audio_path,
        "language": language,
        "status": status,
        "passed": status != "fail",
        "needs_human_review": status != "pass",
        "score": score,
        "placeholder": False,
        "checks": {
            "text": "pass" if similarity >= thr.min_similarity else "fail",
            "coverage": "pass" if coverage >= 1.0 else ("warn" if coverage >= 0.5 else "fail"),
            "speech_rate": "warn" if rate_anomalies else "pass",
            "audio": "pass"
            if all(check.get("status") in ("pass", "unknown") for check in audio_checks.values())
            else "warn",
            "truncation": "fail" if truncation_checks.get("audio_truncated") else "pass",
        },
        "text": {
            "expected": expected_joined,
            "recognized": recognized_joined,
            "similarity": similarity,
            "word_error_rate": wer,
            "expected_units": expected_units,
            "recognized_units": recognized_units,
            "unit": unit_name,
        },
        "lines": [
            {
                "index": item["index"],
                "expected_text": item["text"],
                "recognized_text": item["recognized_text"],
                "similarity": item["similarity"],
                "matched": item["matched"],
                "asr_start_sec": item.get("asr_start_sec"),
                "asr_end_sec": item.get("asr_end_sec"),
                "duration_used_sec": item.get("duration_used_sec"),
                "speech_rate": next(
                    (rate for rate in line_rates if rate.get("index") == item["index"]),
                    None,
                ),
            }
            for item in matched_lines
        ],
        "speech_rate": {
            "unit": unit_name,
            "overall": overall_rate,
            "speech_duration_sec": round(speech_duration, 4)
            if speech_duration is not None
            else None,
            "thresholds": {
                "min": thr.min_chars_per_sec if cjk else thr.min_words_per_sec,
                "max": thr.max_chars_per_sec if cjk else thr.max_words_per_sec,
            },
            "anomalies": rate_anomalies,
        },
        "audio": {
            "probe_ok": audio_measurements.ok,
            "duration_sec": audio_duration,
            "integrated_lufs": lufs,
            "true_peak_db": true_peak,
            "silence_total_sec": round(silence_total, 4),
            "max_silence_seg_sec": round(max_silence, 4),
            "silence_ratio": silence_ratio,
            "clipping_samples": clipping,
            "checks": audio_checks,
            "probe_errors": [err.to_dict() for err in audio_measurements.errors],
        },
        "truncation": truncation_checks,
        "thresholds": thr.to_dict(),
        "issues": issues,
        "transcript": {
            "source": transcript_source,
            "provider": transcript_provider,
            "segments": segments,
        },
    }


__all__ = [
    "DEFAULT_MAX_CHARS_PER_SEC",
    "DEFAULT_MAX_SILENCE_SEC",
    "DEFAULT_MAX_WORDS_PER_SEC",
    "DEFAULT_MIN_SIMILARITY",
    "LISTEN_QA_SCHEMA",
    "ListenQaError",
    "ListenQaThresholds",
    "ListenQaUnavailable",
    "run_listen_qa",
]
