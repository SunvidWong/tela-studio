"""Seed-retry decision tests (app.qa.retry + report outcome_signature)."""

from __future__ import annotations

import pytest
from test_qa_support import clean_spec_dict, make_video, real_ffmpeg

from app.qa.models import ExpectedSpec
from app.qa.pipeline import run_qa
from app.qa.report import build_report_dict, render_text_summary
from app.qa.retry import (
    DEFAULT_REPEAT_THRESHOLD,
    ERROR_TOKEN,
    outcome_digest,
    outcome_signature,
    outcome_tokens,
    should_stop_seed_retry,
)


def _report(*checks: tuple[str, str, str]) -> dict:
    return {"checks": [{"id": cid, "layer": layer, "status": status} for cid, layer, status in checks]}


# The EP003 s3 reading: 14 PASS / 1 WARN (L1 silence) / 0 FAIL, seven times.
SILENCE_WARN = _report(
    ("loudness_lufs", "L1", "pass"),
    ("true_peak", "L1", "pass"),
    ("silence", "L1", "warn"),
    ("asr_alignment", "L2", "skip"),
)
FREEZE_WARN = _report(("freeze_frames", "L1", "warn"))
GREEN = _report(("silence", "L1", "pass"), ("loudness_lufs", "L1", "pass"))


def test_outcome_tokens_only_track_the_non_pass_set():
    assert outcome_tokens(SILENCE_WARN) == ("warn:L1/silence",)
    assert outcome_tokens(GREEN) == ()
    # Timestamps, scores and measured values never enter the signature.
    noisy = {
        "score": 95,
        "checks": [
            {"id": "silence", "layer": "L1", "status": "warn", "start_sec": 11.553, "actual": {"segments": [1]}},
            {"id": "loudness_lufs", "layer": "L1", "status": "pass"},
        ],
    }
    assert outcome_tokens(noisy) == outcome_tokens(SILENCE_WARN)
    # FAIL and WARN on the same check are distinct outcomes.
    assert outcome_tokens(_report(("silence", "L1", "fail"))) != outcome_tokens(_report(("silence", "L1", "warn")))
    # Duplicate rows collapse; order never matters.
    assert outcome_tokens(_report(("b", "L1", "warn"), ("a", "L1", "fail"), ("b", "L1", "warn"))) == (
        "fail:L1/a",
        "warn:L1/b",
    )


def test_outcome_tokens_flag_unusable_reports_instead_of_calling_them_green():
    for broken in (None, {}, {"checks": None}, {"checks": []}, {"checks": "nope"}, "not-a-report"):
        assert outcome_tokens(broken) == (ERROR_TOKEN,), broken
    assert outcome_digest((ERROR_TOKEN,)) != "green"


def test_outcome_digest_is_stable_and_order_independent():
    assert outcome_digest(()) == "green"
    first = outcome_digest(["warn:L1/silence", "fail:L1/black_frames"])
    second = outcome_digest(["fail:L1/black_frames", "warn:L1/silence", "warn:L1/silence"])
    assert first == second
    assert first.startswith("sha256:") and len(first) == len("sha256:") + 16
    assert first != outcome_digest(["warn:L1/silence"])


def test_outcome_signature_shape():
    signature = outcome_signature(SILENCE_WARN)
    assert signature == {
        "digest": outcome_digest(("warn:L1/silence",)),
        "tokens": ["warn:L1/silence"],
        "fail_count": 0,
        "warn_count": 1,
        "green": False,
    }
    assert outcome_signature(GREEN) == {
        "digest": "green",
        "tokens": [],
        "fail_count": 0,
        "warn_count": 0,
        "green": True,
    }
    mixed = outcome_signature(_report(("a", "L1", "fail"), ("b", "L1", "warn"), ("c", "L1", "fail")))
    assert mixed["fail_count"] == 2 and mixed["warn_count"] == 1


def test_identical_warn_on_the_second_seed_stops_the_retry_loop():
    """EP003 s3 section 5.3: seven identical WARNs burned 41.5 min of GPU time."""
    assert should_stop_seed_retry([]).stop is False
    assert should_stop_seed_retry([]).reason == "no_results"

    first = should_stop_seed_retry([SILENCE_WARN])
    assert first.stop is False and first.reason == "outcome_changed" and first.repeats == 1

    second = should_stop_seed_retry([SILENCE_WARN, SILENCE_WARN])
    assert second.stop is True
    assert second.reason == "identical_outcome_repeated"
    assert second.repeats == DEFAULT_REPEAT_THRESHOLD
    assert second.systematic is True
    assert second.tokens == ("warn:L1/silence",)
    assert "prompt/system problem" in second.message()
    assert second.to_dict()["digest"] == outcome_digest(("warn:L1/silence",))

    # All seven seeds counted, as recorded in the diagnosis.
    seven = should_stop_seed_retry([SILENCE_WARN] * 7)
    assert seven.stop is True and seven.repeats == 7


def test_a_different_outcome_resets_the_repeat_counter():
    decision = should_stop_seed_retry([SILENCE_WARN, SILENCE_WARN, FREEZE_WARN])
    assert decision.stop is False
    assert decision.reason == "outcome_changed"
    assert decision.repeats == 1
    assert decision.systematic is False
    assert "another seed may land" in decision.message()


def test_a_green_seed_never_looks_like_a_systematic_failure():
    decision = should_stop_seed_retry([SILENCE_WARN, SILENCE_WARN, GREEN])
    assert decision.stop is True
    assert decision.reason == "green"
    assert decision.systematic is False
    assert decision.digest == "green"
    assert "no retry needed" in decision.message()


def test_repeat_threshold_is_configurable_and_validated():
    three = should_stop_seed_retry([SILENCE_WARN, SILENCE_WARN], repeat_threshold=3)
    assert three.stop is False and three.repeats == 2
    assert should_stop_seed_retry([SILENCE_WARN] * 3, repeat_threshold=3).stop is True
    for bad in (1, 0, -1):
        with pytest.raises(ValueError):
            should_stop_seed_retry([SILENCE_WARN], repeat_threshold=bad)


def test_decisions_accept_signatures_digests_and_token_lists():
    """Runners may persist only the signature, not the whole report."""
    signature = outcome_signature(SILENCE_WARN)
    digest = signature["digest"]
    tokens = tuple(signature["tokens"])
    for history in (
        [signature, signature],
        [digest, digest],
        [tokens, tokens],
        [SILENCE_WARN, signature],
        [digest, signature, SILENCE_WARN],
    ):
        decision = should_stop_seed_retry(history)
        assert decision.stop is True, history
        assert decision.reason == "identical_outcome_repeated", history

    # A persisted green signature is still recognised as a pass.
    assert should_stop_seed_retry([digest, "green"]).reason == "green"
    assert should_stop_seed_retry([outcome_signature(GREEN)]).reason == "green"

    # Repeated unusable reports are repetition, not a pass.
    crash_loop = should_stop_seed_retry([None, None])
    assert crash_loop.stop is True and crash_loop.tokens == (ERROR_TOKEN,)


@real_ffmpeg
def test_qa_report_embeds_the_outcome_signature(tmp_path):
    clip = make_video(tmp_path / "clean.mp4", source="testsrc2", duration=2.0, freq=440, loudnorm=True)
    run = run_qa(str(clip), ExpectedSpec.model_validate(clean_spec_dict()), thumbnail_count=0, run_asr=False)
    report = build_report_dict(run)
    assert report["outcome_signature"] == outcome_signature({"checks": report["checks"]})
    assert report["outcome_signature"]["green"] is (report["warning_count"] == 0 and report["failure_count"] == 0)
    assert should_stop_seed_retry([report, report]).reason == "green"
    # A green run keeps the text summary unchanged.
    assert "Outcome:" not in render_text_summary(report)

    warned = dict(report)
    warned["outcome_signature"] = outcome_signature(SILENCE_WARN)
    assert "Outcome: sha256:" in render_text_summary(warned)
    assert "warn:L1/silence" in render_text_summary(warned)
