"""Character-card similarity endpoint: local fallback, command and HTTP backends."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from test_library_support import (  # noqa: F401
    BASE,
    add_token,
    auth,
    lib,
    write,
)


def _create_character(
    lib,
    name,
    *,
    appearance="",
    description="",
    prompt_tokens=None,
    images=None,
    series_id=None,
):
    root = lib.root
    refs = []
    for index, content in enumerate(images or []):
        relative = f"library/refs/{name.lower()}_{index}.png"
        write(root, relative, content)
        refs.append({"path": relative})
    body = {
        "name": name,
        "role": name.lower(),
        "appearance": appearance,
        "description": description,
        "prompt_tokens": prompt_tokens or [],
        "reference_images": refs,
    }
    if series_id is not None:
        body["series_id"] = series_id
    response = lib.client.post(
        BASE + "/library/characters", json=body, headers=auth(lib, "producer")
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_character_similarity_local_fallback_scores_and_suggestions(lib, monkeypatch):
    monkeypatch.delenv("TELA_CHARACTER_SIMILARITY_CMD", raising=False)
    monkeypatch.delenv("TELA_CHARACTER_SIMILARITY_URL", raising=False)
    target = _create_character(
        lib,
        "Ollie",
        appearance="round face, teal hoodie, yellow backpack, 3d duck kid explorer",
        description="Ollie the yellow duck character in a sunny beach scene",
        prompt_tokens=["3dsrx", "soft clay render"],
        images=[b"ollie-png-1", b"ollie-png-2"],
        series_id="s1",
    )
    duplicate = _create_character(
        lib,
        "Ollie Clone",
        appearance="round face, teal hoodie, yellow backpack, 3d duck kid explorer",
        description="Ollie the yellow duck character in a sunny beach scene",
        prompt_tokens=["3dsrx", "soft clay render"],
        images=[b"ollie-png-1"],
    )
    distinct = _create_character(
        lib,
        "Captain Barnacles",
        appearance="white polar bear, blue uniform, captain hat",
        description="Polar bear captain steering an icebreaker submarine",
        prompt_tokens=["claymation", "underwater"],
        images=[b"bear-png-1"],
    )
    assert distinct["id"] != duplicate["id"]

    response = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={},
        headers=auth(lib, "producer"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["character_id"] == target["id"]
    assert body["backend"] == "local"
    assert body["provider"] == "tela"
    assert body["model"] == "local_feature_hash"
    assert body["semantic"] is False
    assert body["reliability"] == "low"
    assert body["advisory"] is True
    assert body["mode"] == "auto"
    assert body["thresholds"] == {"duplicate": 0.8, "related": 0.65}
    assert body["compared_count"] == 2
    assert body["truncated"] is False
    comparisons = {item["candidate"]["id"]: item for item in body["comparisons"]}
    # Same reference image bytes -> image component 1.0; identical text -> 1.0.
    dup = comparisons[duplicate["id"]]
    assert dup["score"] >= 0.95
    assert dup["suggestion"] == "advisory_same_character_suspected"
    assert dup["advisory"] is True
    assert dup["within_threshold"] is False
    assert dup["components"]["text"] >= 0.9
    assert dup["components"]["image"] == pytest.approx(1.0)
    assert dup["components"]["image_method"]["method"] == "sha256_exact"
    other = comparisons[distinct["id"]]
    assert other["score"] < body["related_threshold"]
    assert other["suggestion"] == "distinct"
    assert body["comparisons"][0]["candidate"]["id"] == duplicate["id"]
    assert body["best_match"]["candidate"]["id"] == duplicate["id"]
    assert [item["character_id"] for item in body["suggestions"]] == [duplicate["id"]]
    assert body["reference_images_considered"] == 2
    assert body["notes"] and "local deterministic" in body["notes"][0]
    # Read-only tokens cannot trigger the compute endpoint (external/ffmpeg I/O).
    reader_denied = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={},
        headers=auth(lib, "reader"),
    )
    assert reader_denied.status_code == 403

    # Candidate filter + threshold override + include_details=false.
    filtered = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={
            "candidate_ids": [distinct["id"], duplicate["id"]],
            "threshold": 0.95,
            "include_details": False,
        },
        headers=auth(lib, "producer"),
    )
    assert filtered.status_code == 200, filtered.text
    filtered_body = filtered.json()
    assert filtered_body["duplicate_threshold"] == 0.95
    assert filtered_body["related_threshold"] == 0.8
    assert filtered_body["compared_count"] == 2
    assert "components" not in filtered_body["comparisons"][0]
    # Two candidates very close in score, both above 0.95.
    assert filtered_body["best_match"]["score"] >= 0.95

    # Text-only mode ignores images.
    text_only = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={"candidate_ids": [distinct["id"]], "mode": "text"},
        headers=auth(lib, "producer"),
    )
    assert text_only.status_code == 200, text_only.text
    text_comp = text_only.json()["comparisons"][0]
    assert text_comp["score"] == pytest.approx(text_comp["components"]["text"])

    # Invalid / edge requests.
    self_candidate = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={"candidate_ids": [target["id"]]},
        headers=auth(lib, "producer"),
    )
    assert self_candidate.status_code == 422
    assert self_candidate.json()["code"] == "invalid_input"
    missing = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={"candidate_ids": ["char_missing"]},
        headers=auth(lib, "producer"),
    )
    assert missing.status_code == 404
    bad_mode = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={"mode": "bogus"},
        headers=auth(lib, "producer"),
    )
    assert bad_mode.status_code == 422
    unknown = lib.client.post(
        BASE + "/library/characters/char_missing/similarity",
        json={},
        headers=auth(lib, "producer"),
    )
    assert unknown.status_code == 404
    no_candidates = _create_character(lib, "Lonely")
    solo = lib.client.post(
        BASE + f"/library/characters/{no_candidates['id']}/similarity",
        json={},
        headers=auth(lib, "producer"),
    )
    # Only other existing characters are candidates; best_match may exist.
    assert solo.status_code == 200
    assert solo.json()["compared_count"] == 3

    # Series-scoped token cannot compare a character from another series.
    add_token(lib, "other_reader", ["read"], series=["s2"])
    scoped = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={},
        headers=auth(lib, "other_reader"),
    )
    assert scoped.status_code == 403
    # Missing reference image files are reported, not fatal.
    broken = _create_character(lib, "Broken")
    with lib.app.state.db.write() as db:
        db.execute(
            "UPDATE library_character SET reference_images_json=? WHERE id=?",
            (json.dumps([{"path": "library/refs/does_not_exist.png"}]), broken["id"]),
        )
    broken_resp = lib.client.post(
        BASE + f"/library/characters/{broken['id']}/similarity",
        json={"candidate_ids": [target["id"]]},
        headers=auth(lib, "producer"),
    )
    assert broken_resp.status_code == 200, broken_resp.text
    assert broken_resp.json()["missing_reference_images"] == [
        "library/refs/does_not_exist.png"
    ]


def _write_fake_command(tmp_path: Path, *, mode: str = "ok") -> Path:
    script = tmp_path / "fake_similarity.py"
    script.write_text(
        f"""
import argparse, json, sys, time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--request")
parser.add_argument("--out-path")
parser.add_argument("--seen")
args = parser.parse_args()
request = json.loads(Path(args.request).read_text(encoding="utf8"))
if args.seen:
    Path(args.seen).write_text(json.dumps(request), encoding="utf8")
mode = {mode!r}
if mode == "sleep":
    time.sleep(5)
if mode == "fail":
    print("boom", file=sys.stderr)
    raise SystemExit(3)
if mode == "bad_ids":
    payload = {{"scores": [{{"candidate_id": "char_wrong", "score": 0.5}}]}}
elif mode == "bad_score":
    payload = {{"scores": [{{"candidate_id": item["candidate_id"], "score": 1.7}} for item in request["pairs"]]}}
else:
    payload = {{
        "provider": "fake-clip",
        "model": "clip-vit-b32",
        "model_version": "test",
        "scores": [
            {{
                "candidate_id": item["candidate_id"],
                "score": 0.91 if item["candidate_id"] == request["candidates"][0]["id"] else 0.21,
                "details": {{"why": "fake"}},
            }}
            for item in request["pairs"]
        ],
    }}
Path(args.out_path).write_text(json.dumps(payload), encoding="utf8")
""",
        encoding="utf8",
    )
    return script


def test_character_similarity_command_backend_and_errors(lib, monkeypatch, tmp_path):
    target = _create_character(
        lib,
        "Ollie",
        appearance="yellow duck",
        images=[b"ollie-image-bytes"],
    )
    other = _create_character(lib, "Pinch", appearance="crab")
    script = _write_fake_command(tmp_path, mode="ok")
    seen_path = tmp_path / "seen-request.json"
    command = json.dumps(
        [
            sys.executable,
            str(script),
            "--request",
            "{request_json}",
            "--out-path",
            "{out_path}",
            "--seen",
            str(seen_path),
        ]
    )
    monkeypatch.setenv("TELA_CHARACTER_SIMILARITY_CMD", command)
    monkeypatch.delenv("TELA_CHARACTER_SIMILARITY_URL", raising=False)
    response = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={"threshold": 0.9},
        headers=auth(lib, "producer"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["backend"] == "command"
    assert body["provider"] == "fake-clip"
    assert body["model"] == "clip-vit-b32"
    assert body["model_version"] == "test"
    assert body["semantic"] is True
    assert body["reliability"] == "high"
    assert body["advisory"] is False
    assert body["compared_count"] == 1
    comparison = body["comparisons"][0]
    assert comparison["candidate"]["id"] == other["id"]
    assert comparison["score"] == pytest.approx(0.91)
    assert comparison["suggestion"] == "same_character_suspected"
    assert comparison["advisory"] is False
    assert comparison["details"] == {"why": "fake"}
    assert comparison["within_threshold"] is True
    assert body["thresholds"] == {"duplicate": 0.9, "related": 0.75}
    seen = json.loads(seen_path.read_text(encoding="utf8"))
    assert seen["schema"] == "tela.character_similarity.request/1"
    assert seen["target"]["id"] == target["id"]
    assert seen["candidates"][0]["id"] == other["id"]
    assert seen["pairs"][0]["candidate_id"] == other["id"]
    assert seen["options"]["threshold"] == 0.9
    target_image = seen["target"]["reference_images"][0]
    assert target_image["data_uri"].startswith("data:image/png;base64,")
    assert target_image["sha256"]
    assert target_image["resolved_path"].startswith(str(lib.root))

    # Invalid candidate ids / invalid score -> 502 similarity_invalid_output.
    for mode, reason in (("bad_ids", "candidate_ids_mismatch"), ("bad_score", "score_out_of_range")):
        monkeypatch.setenv(
            "TELA_CHARACTER_SIMILARITY_CMD",
            json.dumps(
                [
                    sys.executable,
                    str(_write_fake_command(tmp_path, mode=mode)),
                    "--request",
                    "{request_json}",
                    "--out-path",
                    "{out_path}",
                ]
            ),
        )
        bad = lib.client.post(
            BASE + f"/library/characters/{target['id']}/similarity",
            json={},
            headers=auth(lib, "producer"),
        )
        assert bad.status_code == 502, (mode, bad.text)
        assert bad.json()["code"] == "similarity_invalid_output"
        assert bad.json()["details"]["reason"] == reason

    # Non-zero exit -> 502 similarity_failed.
    monkeypatch.setenv(
        "TELA_CHARACTER_SIMILARITY_CMD",
        json.dumps(
            [
                sys.executable,
                str(_write_fake_command(tmp_path, mode="fail")),
                "--request",
                "{request_json}",
                "--out-path",
                "{out_path}",
            ]
        ),
    )
    failed = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={},
        headers=auth(lib, "producer"),
    )
    assert failed.status_code == 502
    assert failed.json()["code"] == "similarity_failed"
    assert failed.json()["details"]["returncode"] == 3
    assert "stderr_tail" not in failed.json()["details"]

    # Timeout -> 504 similarity_timeout.
    monkeypatch.setenv("TELA_CHARACTER_SIMILARITY_TIMEOUT", "0.2")
    monkeypatch.setenv(
        "TELA_CHARACTER_SIMILARITY_CMD",
        json.dumps(
            [
                sys.executable,
                str(_write_fake_command(tmp_path, mode="sleep")),
                "--request",
                "{request_json}",
                "--out-path",
                "{out_path}",
            ]
        ),
    )
    timed_out = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={},
        headers=auth(lib, "producer"),
    )
    assert timed_out.status_code == 504
    assert timed_out.json()["code"] == "similarity_timeout"

    # Invalid command template placeholder -> 503 similarity_not_configured.
    monkeypatch.setenv("TELA_CHARACTER_SIMILARITY_CMD", "{not_a_placeholder}")
    not_configured = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={},
        headers=auth(lib, "producer"),
    )
    assert not_configured.status_code == 503
    assert not_configured.json()["code"] == "similarity_not_configured"


def test_character_similarity_http_backend_contract_and_egress_guard(
    lib, monkeypatch
):
    import app.library.similarity as similarity_module

    target = _create_character(lib, "Ollie", appearance="duck")
    other = _create_character(lib, "Pinch", appearance="crab")
    calls: list[dict] = []

    def fake_post(url, request_doc, timeout):
        calls.append({"url": url, "request": request_doc, "timeout": timeout})
        return {
            "provider": "clip-http",
            "model": "openai/clip-vit-large",
            "scores": [
                {"candidate_id": doc["id"], "score": 0.72}
                for doc in request_doc["candidates"]
            ],
        }

    monkeypatch.setattr(similarity_module, "_post_json", fake_post)
    monkeypatch.setenv("TELA_CHARACTER_SIMILARITY_URL", "http://127.0.0.1:9123/similarity")
    monkeypatch.delenv("TELA_CHARACTER_SIMILARITY_CMD", raising=False)
    response = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={},
        headers=auth(lib, "producer"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["backend"] == "http"
    assert body["provider"] == "clip-http"
    assert body["model"] == "openai/clip-vit-large"
    assert body["comparisons"][0]["candidate"]["id"] == other["id"]
    assert body["comparisons"][0]["score"] == pytest.approx(0.72)
    assert body["comparisons"][0]["suggestion"] == "related_or_variant"
    assert len(calls) == 1
    assert calls[0]["url"] == "http://127.0.0.1:9123/similarity"
    assert calls[0]["request"]["schema"] == "tela.character_similarity.request/1"

    # Non-loopback HTTP is blocked unless explicitly allowed.
    monkeypatch.setenv("TELA_CHARACTER_SIMILARITY_URL", "http://example.com/similarity")
    monkeypatch.delenv("TELA_CHARACTER_SIMILARITY_ALLOW_REMOTE", raising=False)
    blocked = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={},
        headers=auth(lib, "producer"),
    )
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "similarity_egress_blocked"
    # Remote https also requires explicit opt-in (images leave the host).
    monkeypatch.setenv("TELA_CHARACTER_SIMILARITY_URL", "https://example.com/similarity")
    blocked_https = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={},
        headers=auth(lib, "producer"),
    )
    assert blocked_https.status_code == 403
    assert blocked_https.json()["code"] == "similarity_egress_blocked"
    monkeypatch.setenv("TELA_CHARACTER_SIMILARITY_ALLOW_REMOTE", "1")
    allowed = lib.client.post(
        BASE + f"/library/characters/{target['id']}/similarity",
        json={},
        headers=auth(lib, "producer"),
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["backend"] == "http"
    assert len(calls) == 2
