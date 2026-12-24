"""REST API tests for /api/v1/prompts/* endpoints."""

from __future__ import annotations

from app.prompts import shot_qa

BASE = "/api/v1"


def _spec():
    return {
        "mode": "I2VA",
        "duration": 5,
        "aesthetic": "2D 动画",
        "references": [
            {"kind": "start_frame"},
            {"kind": "character", "name": "Mia"},
        ],
        "description": "Mia lifts the lantern and steps onto the pier.",
        "dialogue": [{"text": "我们走吧。", "speaker": "Mia"}],
    }


def test_compile_validate_and_patch_endpoints(client):
    response = client.post(f"{BASE}/prompts/compile", json=_spec())
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ok"] is True
    assert data["mode"] == "I2VA"
    assert data["issues"] == []
    prompt = data["prompt"]
    assert prompt.startswith(
        "For the target video, at 0.00 seconds into the target video, <Picture 1>"
    )
    assert "<d>[Chinese] 我们走吧。</d>" in prompt
    assert "non_diegetic_music:\nN/A" in prompt
    assert data["sections"]["integrated_multimodal_description"]
    assert data["metadata"]["character_count"] == 1
    assert data["metadata"]["dialogue_count"] == 1

    validate = client.post(
        f"{BASE}/prompts/validate",
        json={"prompt": prompt, "mode": "I2VA", "duration": 5, "images": 2},
    )
    assert validate.status_code == 200, validate.text
    validated = validate.json()
    assert validated["ok"] is True
    assert validated["mode"] == "I2VA"
    assert validated["needs_rebuild"] is False
    assert validated["risks"] == []

    bad = client.post(
        f"{BASE}/prompts/validate",
        json={
            "prompt": (
                "integrated_multimodal_description:\n"
                "From 0.00s to 1.50s: 中文 [Shot 1] 招牌上有字\n"
                "overall_soundscape:\n\n"
                "non_diegetic_music:\n\n"
            ),
            "include_risks": True,
        },
    )
    assert bad.status_code == 200
    bad_data = bad.json()
    assert bad_data["ok"] is False
    assert any("Chinese" in item for item in bad_data["issues"])
    assert any("overall_soundscape" in item for item in bad_data["issues"])
    assert any(item["level"] == "A" for item in bad_data["risks"])

    patch = client.post(
        f"{BASE}/prompts/compile",
        json={
            "prompt": (
                "integrated_multimodal_description:\n"
                "From 0.00s to 1.50s: 中文剧情 Mia lifts the lantern.\n"
                "<d>[Chinese] 旧词</d>\n"
                "overall_soundscape:\n\n"
                "non_diegetic_music:\n无\n"
            ),
            "mode": "I2VA",
            "duration": 5,
            "references": [{"kind": "start_frame"}, {"kind": "character", "name": "Mia"}],
            "dialogue": [{"text": "新词", "speaker": "Mia"}],
        },
    )
    assert patch.status_code == 200, patch.text
    patched = patch.json()
    assert patched["ok"] is True
    assert "[Shot 1] Live-action, cinematic, Mia lifts the lantern." in patched["prompt"]
    assert "<d>[Chinese] 新词</d>" in patched["prompt"]
    assert "旧词" not in patched["prompt"]
    assert "non_diegetic_music:\nN/A" in patched["prompt"]


def test_compile_endpoint_validation_errors(client):
    missing = client.post(f"{BASE}/prompts/compile", json={})
    assert missing.status_code == 422
    data = missing.json()
    assert data["code"] == "invalid_input"
    assert data["details"]["reason"] == "missing_description"

    bad_mode = client.post(
        f"{BASE}/prompts/compile",
        json={"mode": "BAD", "description": "Mia walks."},
    )
    assert bad_mode.status_code == 422

    bad_type = client.post(
        f"{BASE}/prompts/compile",
        json={"description": "Mia walks.", "unexpected": True},
    )
    assert bad_type.status_code == 422

    too_long = client.post(
        f"{BASE}/prompts/compile",
        json={"description": "Mia walks.", "duration": 20},
    )
    assert too_long.status_code == 422

    no_refs = client.post(
        f"{BASE}/prompts/compile",
        json={"mode": "R2VA", "description": "Mia walks."},
    )
    assert no_refs.status_code == 422
    assert no_refs.json()["details"]["reason"] == "missing_references"


def test_compile_and_validate_accept_ref2va_alias(client):
    response = client.post(
        f"{BASE}/prompts/compile",
        json={
            "mode": "Ref2VA",
            "duration": 5,
            "references": [
                {"kind": "character", "name": "Mia"},
                {"kind": "scene", "name": "Harbor"},
            ],
            "description": "Mia waits on the pier.",
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ok"] is True
    assert data["mode"] == "R2VA"
    assert "subject_definitions:" in data["prompt"]
    assert "integrated_multimodal_description:" not in data["prompt"]

    validated = client.post(
        f"{BASE}/prompts/validate",
        json={"prompt": data["prompt"], "mode": "Ref2VA", "duration": 5},
    )
    assert validated.status_code == 200
    assert validated.json()["ok"] is True


def test_coach_endpoint_anchors_and_guard(client):
    original = (
        "subject_definitions:\n"
        "<Subject 1> is Mia (S1) in <Picture 1>.\n\n"
        "detailed_description:\n"
        "[Shot 1] Cinematic, Mia opens the door. 图1= Mia 0.00-2.00 Mia turns.\n\n"
        "overall_soundscape:\nwind\n\n"
        "non_diegetic_music:\nN/A\n"
    )
    anchors_only = client.post(
        f"{BASE}/prompts/coach",
        json={"original": original, "include_rules": True},
    )
    assert anchors_only.status_code == 200, anchors_only.text
    payload = anchors_only.json()
    assert payload["ok"] is True
    assert "subject_definitions:" in payload["anchors"]
    assert "[Shot 1]" in payload["anchors"]
    assert "0.00-2.00" in payload["anchors"]
    assert "图1=" in payload["anchors"]
    assert payload["rules"] and "格式铁律" in payload["rules"]
    assert payload["needs_retry"] is False

    candidate = original.replace("Mia opens the door.", "Mia slowly pulls the door open.")
    good = client.post(
        f"{BASE}/prompts/coach",
        json={"original": original, "candidate": candidate},
    )
    assert good.status_code == 200
    assert good.json()["ok"] is True
    assert good.json()["missing"] == []

    broken = client.post(
        f"{BASE}/prompts/coach",
        json={"original": original, "candidate": "画面：门\n镜头：中景\nMia opens the door."},
    )
    assert broken.status_code == 200
    data = broken.json()
    assert data["ok"] is False
    assert data["needs_retry"] is True
    assert "[Shot 1]" in data["missing"]
    assert data["feedback"] and "必须保留原文" in data["feedback"]

    dump = (
        "需要判断用户当前提示词是六段格式，需要输出 JSON。系统规则要求只输出 JSON，"
        "我们应保留原有标题，因此我先分析再给出结果。"
    )
    reasoning = client.post(
        f"{BASE}/prompts/coach",
        json={"original": original, "candidate": dump},
    )
    assert reasoning.status_code == 200
    assert reasoning.json()["reasoning_dump"] is True
    assert reasoning.json()["ok"] is False


def test_shot_qa_template_endpoint_and_auth(client):
    response = client.get(f"{BASE}/prompts/shot-qa")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["profile"] == "shot_qa"
    assert data["checklist"] == list(shot_qa.SHOT_QA_CHECKLIST)
    assert len(data["items"]) == 6
    assert data["items"][5]["title_zh"] == "年代穿帮"
    assert data["system_prompt"] == shot_qa.SHOT_QA_SYSTEM_PROMPT
    assert "face_age_consistency" in data["checklist_text"]

    # New endpoints require authentication like the rest of /api/v1.
    client.headers.pop("Authorization", None)
    assert client.post(f"{BASE}/prompts/compile", json=_spec()).status_code == 401
    assert client.get(f"{BASE}/prompts/shot-qa").status_code == 401
