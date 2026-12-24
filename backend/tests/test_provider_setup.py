"""Provider setup assistant tests (docs -> draft -> test -> save; no network)."""

from __future__ import annotations

import json

import httpx
from test_generation_support import admin_env, env  # noqa: F401 (fixtures)

from app.providers.fake import FakeProvider

DOCS_LLM = """
# DeepSeek compatible API
Base URL: https://api.deepseek.com/v1/chat/completions
Authorization: Bearer <YOUR_API_KEY>
Models: deepseek-chat, deepseek-reasoner
POST /chat/completions
{"model": "deepseek-chat", "messages": [{"role": "user", "content": "hi"}]}
"""


def _fake_secret() -> str:
    return "sk-" + "test" + "a" * 24


def test_setup_draft_static_fallback_and_no_secret_echo(admin_env):
    env = admin_env
    docs = DOCS_LLM + "\nExample key accidentally pasted: " + _fake_secret() + "\n"
    response = env.post("models", "/providers/setup:draft", json={"docs": docs})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["schema"] == "tela.providers.setup/1"
    assert body["source"] == "template"
    assert body["kind"] == "llm"
    assert body["provider_id"] == "deepseek"
    assert body["base_url"] == "https://api.deepseek.com/v1"
    assert body["models"] == ["deepseek-chat", "deepseek-reasoner"]
    assert body["default_model"] == "deepseek-chat"
    assert body["local"] is False
    adapter = body["adapter"]
    assert adapter["type"] == "openai-compatible"
    assert adapter["path"] == "/chat/completions"
    assert adapter["poll_url"] is None
    assert adapter["result_json_path"] == "choices.0.message.content"
    assert adapter["models_path"] == "/models"
    assert adapter["auth_header"] == "Authorization" and adapter["auth_prefix"] == "Bearer"
    assert adapter["field_placeholders"]["model"] == "model"
    assert adapter["models_fetch"]["path"] == "/models"
    assert body["env"]["api_key_env"] == "TELA_DEEPSEEK_API_KEY"
    assert any("<YOUR_API_KEY>" in line for line in body["env"]["export_lines"])
    assert body["route"] == {
        "task": "script.generate",
        "target": {"provider": "deepseek", "model": "deepseek-chat"},
        "local_only": False,
    }
    assert body["llm"]["used"] is False
    assert body["llm"]["reason"] == "no_llm_provider"
    assert body["missing"] == []
    assert body["user_actions"] == ["fill_api_key", "test_connection", "save_setup"]
    warnings = body["warnings"]
    assert any("no_llm_provider" in text for text in warnings)
    assert any("疑似 API key" in text for text in warnings)
    assert _fake_secret() not in response.text


def test_setup_draft_kind_detection_image_video_comfyui(admin_env):
    env = admin_env
    image_docs = """
    Image generation: POST https://api.example.org/v1/images/generations
    Authorization: Bearer <KEY>
    model: flux-pro
    Response: {"data":[{"url": "https://..."}]} -> data[0].url
    """
    image = env.post("models", "/providers/setup:draft", json={"docs": image_docs}).json()
    assert image["kind"] == "image"
    assert image["base_url"] == "https://api.example.org/v1"
    assert image["adapter"]["type"] == "openai-images"
    assert image["adapter"]["path"] == "/images/generations"
    assert image["adapter"]["result_json_path"] == "data.0.url"
    assert image["models"] == ["flux-pro"]
    assert image["route"]["task"] == "image.generate"

    video_docs = """
    Video API https://api.veo.video/v1/videos/generations
    POST /videos/generations {"model": "veo-3", "prompt": "..."}
    Poll GET /videos/{id} ; result video_url in data.0.url
    Header: X-API-Key: <KEY>
    """
    video = env.post("models", "/providers/setup:draft", json={"docs": video_docs}).json()
    assert video["kind"] == "video"
    assert video["base_url"] == "https://api.veo.video/v1"
    assert video["adapter"]["type"] == "async-poll"
    assert video["adapter"]["poll_url"] == "/videos/{id}"
    assert video["adapter"]["auth_header"] == "X-API-Key"
    assert video["adapter"]["auth_prefix"] == ""
    assert video["models"] == ["veo-3"]

    comfy_docs = """
    ComfyUI is at http://127.0.0.1:8188
    POST /prompt with API workflow JSON (class_type nodes)
    poll GET /history/{id}
    """
    comfy = env.post("models", "/providers/setup:draft", json={"docs": comfy_docs}).json()
    assert comfy["kind"] == "comfyui" and comfy["provider_id"] == "comfyui-local"
    assert comfy["base_url"] == "http://127.0.0.1:8188"
    assert comfy["local"] is True
    assert comfy["adapter"]["type"] == "comfyui-prompt"
    assert comfy["adapter"]["path"] == "/prompt"
    assert comfy["adapter"]["poll_url"] == "/history/{id}"
    assert comfy["adapter"]["field_placeholders"]["prompt"] == "{{prompt}}"
    assert comfy["env"]["env_vars"]["TELA_COMFYUI_BASE_URL"] == "http://127.0.0.1:8188"


def test_setup_draft_uses_registered_llm_and_merges(admin_env):
    env = admin_env
    llm_json = {
        "provider_id": "acme-llm",
        "name": "Acme LLM",
        "kind": "llm",
        "base_url": "https://acme.example.com/v1/chat/completions",
        "models": ["acme-large", "acme-small"],
        "default_model": "acme-large",
        "adapter": {
            "type": "openai-compatible",
            "path": "/chat/completions",
            "pollUrl": "/tasks/{id}",
            "resultJsonPath": "choices.0.message.content",
            "authHeader": "X-API-Key",
            "authPrefix": "",
            "fieldPlaceholders": {"prompt": "messages"},
        },
        "notes": "doc says custom header",
    }
    env.runtime.providers.register(
        FakeProvider("doc-llm", ["doc-model"], text=json.dumps(llm_json))
    )
    response = env.post(
        "models",
        "/providers/setup:draft",
        json={"docs": DOCS_LLM, "provider": "doc-llm", "model": "doc-model", "task": "prompt.write"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "llm"
    assert body["llm"]["used"] is True
    assert body["llm"]["provider"] == "doc-llm" and body["llm"]["model"] == "doc-model"
    assert body["provider_id"] == "acme-llm"
    assert body["name"] == "Acme LLM"
    assert body["base_url"] == "https://acme.example.com/v1"
    assert body["models"] == ["acme-large", "acme-small"]
    assert body["default_model"] == "acme-large"
    adapter = body["adapter"]
    assert adapter["auth_header"] == "X-API-Key" and adapter["auth_prefix"] == ""
    assert adapter["poll_url"] == "/tasks/{id}"
    assert adapter["field_placeholders"]["messages"] == "messages"
    assert body["route"]["task"] == "prompt.write"
    assert body["route"]["target"] == {"provider": "acme-llm", "model": "acme-large"}
    assert body["notes"] == "doc says custom header"

    # Auto selection picks the registered non-fake provider without explicit provider.
    auto = env.post("models", "/providers/setup:draft", json={"docs": DOCS_LLM})
    assert auto.status_code == 200 and auto.json()["llm"]["used"] is True

    # Invalid LLM JSON falls back to the deterministic template with clear reason.
    env.runtime.providers.register(FakeProvider("bad-llm", ["m"], text="not json at all"))
    bad = env.post(
        "models",
        "/providers/setup:draft",
        json={"docs": DOCS_LLM, "provider": "bad-llm", "model": "m"},
    ).json()
    assert bad["source"] == "template" and bad["llm"]["used"] is False
    assert bad["llm"]["reason"] == "llm_invalid_json"
    assert any("llm_invalid_json" in text for text in bad["warnings"])
    assert bad["base_url"] == "https://api.deepseek.com/v1"

    missing = env.post(
        "models",
        "/providers/setup:draft",
        json={"docs": DOCS_LLM, "provider": "does-not-exist"},
    ).json()
    assert missing["source"] == "template"
    assert missing["llm"]["reason"] == "requested_provider_not_registered"

    disabled = env.post(
        "models",
        "/providers/setup:draft",
        json={"docs": DOCS_LLM, "prefer_llm": False},
    ).json()
    assert disabled["source"] == "template" and disabled["llm"]["reason"] == "prefer_llm_disabled"


def _public_resolver(host: str, port: int) -> list[str]:
    mapping = {
        "api.example.com": "93.184.216.34",
        "down.example.net": "93.184.216.35",
    }
    return [mapping.get(host, "93.184.216.34")]


def test_setup_connection_test_endpoint_never_persists_or_echoes_key(admin_env):
    env = admin_env
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            {
                "path": request.url.path,
                "host": request.url.host,
                "host_header": request.headers.get("host"),
                "sni": request.extensions.get("sni_hostname"),
                "auth": request.headers.get("authorization"),
                "key_header": request.headers.get("x-api-key"),
            }
        )
        if request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json={"data": [{"id": "qwen-max"}, {"id": "qwen-vl-max"}]},
            )
        if request.url.path == "/v1/unauthorized/models":
            return httpx.Response(401, json={"error": "bad key"})
        raise httpx.ConnectError("refused")

    env.app.state.provider_setup_transport = httpx.MockTransport(handler)
    env.app.state.provider_setup_resolver = _public_resolver
    secret = _fake_secret()

    ok = env.post(
        "models",
        "/providers/setup:test",
        json={
            "base_url": "https://api.example.com/v1/chat/completions",
            "models_path": "/models",
            "api_key": secret,
        },
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["schema"] == "tela.providers.setup.test/1"
    assert body["ok"] is True
    assert body["status_code"] == 200
    assert body["url"] == "https://api.example.com/v1/models"
    assert body["models"] == ["qwen-max", "qwen-vl-max"] and body["model_count"] == 2
    assert body["key_persisted"] is False
    assert seen[0]["path"] == "/v1/models" and seen[0]["auth"] == "Bearer " + secret
    # SSRF pinning: request goes to the validated IP with the original Host/SNI.
    assert seen[0]["host"] == "93.184.216.34"
    assert seen[0]["host_header"] == "api.example.com"
    assert seen[0]["sni"] == "api.example.com"
    assert secret not in ok.text

    custom = env.post(
        "models",
        "/providers/setup:test",
        json={
            "base_url": "https://api.example.com/v1",
            "models_path": "/models",
            "auth_header": "X-API-Key",
            "auth_prefix": "",
            "api_key": secret,
        },
    ).json()
    assert custom["ok"] is True and seen[-1]["key_header"] == secret

    bad = env.post(
        "models",
        "/providers/setup:test",
        json={"base_url": "https://api.example.com/v1/unauthorized", "api_key": secret},
    ).json()
    assert bad["ok"] is False and bad["error"]["code"] == "auth_failed"
    assert secret not in json.dumps(bad)
    assert "認證失敗" in bad["error"]["message"]

    unreachable = env.post(
        "models",
        "/providers/setup:test",
        json={"base_url": "https://down.example.net/v2"},
    ).json()
    assert unreachable["ok"] is False and unreachable["error"]["code"] == "unreachable"

    assert env.post("models", "/providers/setup:test", json={"base_url": "not a url"}).status_code == 422
    assert (
        env.post(
            "models",
            "/providers/setup:test",
            json={"base_url": "https://api.example.com/v1", "models_path": "https://evil.example"},
        ).status_code
        == 422
    )
    assert env.get("reader", "/providers/setup").json() == {"setups": [], "count": 0}


def test_setup_save_and_list_optimistic_lock_and_secret_scrubbing(admin_env):
    env = admin_env
    draft = env.post("models", "/providers/setup:draft", json={"docs": DOCS_LLM}).json()
    secret = _fake_secret()
    save_body = {
        "provider_id": draft["provider_id"],
        "name": draft["name"],
        "kind": draft["kind"],
        "base_url": draft["base_url"],
        "models": draft["models"],
        "default_model": draft["default_model"],
        "adapter": {**draft["adapter"], "api_key": secret, "note": "Bearer " + secret},
        "env": draft["env"],
        "route": draft["route"],
        "notes": "from docs",
        "source": draft["source"],
    }
    saved = env.post("models", "/providers/setup:save", json=save_body)
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["saved"] is True and body["persisted_key"] is False
    assert body["setup"]["provider_id"] == "deepseek"
    assert body["setup"]["kind"] == "llm"
    assert body["setup"]["version"] == 1
    assert body["setup"]["adapter"]["api_key"] == "[REDACTED]"
    assert body["setup"]["adapter"]["note"] == "[REDACTED]"
    assert body["env_snippet"]["api_key_env"] == "TELA_DEEPSEEK_API_KEY"
    assert any("TELA_DEEPSEEK_API_KEY" in line for line in body["env_snippet"]["export_lines"])
    assert secret not in saved.text
    assert len(body["next_steps"]) == 3

    # API keys at the top level are rejected by schema (extra=forbid).
    rejected = env.post("models", "/providers/setup:save", json={**save_body, "api_key": secret})
    assert rejected.status_code == 422

    # Updating requires the current expected_version.
    stale = env.post("models", "/providers/setup:save", json=save_body)
    assert stale.status_code == 409 and stale.json()["code"] == "stale_version"
    assert stale.json()["details"]["current_version"] == 1
    updated = env.post(
        "models",
        "/providers/setup:save",
        json={**save_body, "expected_version": 1, "notes": "updated"},
    )
    assert updated.status_code == 200
    assert updated.json()["setup"]["version"] == 2

    listing = env.get("reader", "/providers/setup")
    assert listing.status_code == 200
    doc = listing.json()
    assert doc["count"] == 1 and doc["setups"][0]["notes"] == "updated"
    assert secret not in listing.text
    assert env.get("reader", "/providers/setup").json()["setups"][0]["created_by"] == "models"

    # scope checks
    assert env.post("reader", "/providers/setup:draft", json={"docs": DOCS_LLM}).status_code == 403
    assert env.post("writer", "/providers/setup:draft", json={"docs": DOCS_LLM}).status_code == 403
    assert env.post("models", "/providers/setup:draft", json={"docs": ""}).status_code == 422
    assert env.client.post("/api/v1/providers/setup:draft", json={"docs": DOCS_LLM}).status_code == 401


def test_setup_draft_missing_url_returns_template_with_missing(admin_env):
    env = admin_env
    body = env.post(
        "models",
        "/providers/setup:draft",
        json={"docs": "這是一份沒有網址的能力說明，只有 prompt 與 model 欄位。"},
    ).json()
    assert body["source"] == "template"
    assert body["base_url"] is None
    assert "base_url" in body["missing"]
    assert any("base URL" in text for text in body["warnings"])


def test_setup_connection_test_blocks_ssrf_targets(admin_env):
    env = admin_env
    env.app.state.provider_setup_resolver = _public_resolver
    env.app.state.provider_setup_transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"data": [{"id": "should-not-run"}]})
    )
    blocked = [
        ("http://169.254.169.254/latest/meta-data", "link_local_or_metadata"),
        ("http://[fd00:ec2::254]/latest/meta-data", "link_local_or_metadata"),
        ("http://127.0.0.1:11434", "loopback_blocked"),
        ("http://[::1]:8188", "loopback_blocked"),
        ("http://10.0.0.5:8000", "private_network_blocked"),
        ("http://192.168.1.10/v1", "private_network_blocked"),
        ("http://[fe80::1]/v1", "link_local_or_metadata"),
    ]
    for base_url, reason in blocked:
        response = env.post(
            "admin",
            "/providers/setup:test",
            json={"base_url": base_url, "api_key": _fake_secret()},
        )
        assert response.status_code == 422, (base_url, response.text)
        body = response.json()
        assert body["code"] == "ssrf_blocked", (base_url, body)
        assert body["details"]["reason"] == reason, (base_url, body)
        assert _fake_secret() not in response.text

    # A hostname resolving to a private IP is rejected too.
    env.app.state.provider_setup_resolver = lambda host, port: ["10.1.2.3"]
    private_dns = env.post(
        "models", "/providers/setup:test", json={"base_url": "https://internal.example/v1"}
    )
    assert private_dns.status_code == 422
    assert private_dns.json()["code"] == "ssrf_blocked"

    # Mixed DNS answers: one public + one private/link-local rejects the whole host.
    for answers in (
        ["93.184.216.34", "10.1.2.3"],
        ["93.184.216.34", "169.254.169.254"],
    ):
        env.app.state.provider_setup_resolver = lambda host, port, answers=answers: answers
        mixed = env.post(
            "admin", "/providers/setup:test", json={"base_url": "https://mixed.example/v1"}
        )
        assert mixed.status_code == 422 and mixed.json()["code"] == "ssrf_blocked"

    # allow_private is admin-only; models-only tokens get 403.
    env.app.state.provider_setup_resolver = _public_resolver
    forbidden = env.post(
        "models",
        "/providers/setup:test",
        json={"base_url": "http://127.0.0.1:11434", "allow_private": True},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["details"]["reason"] == "allow_private_requires_admin"

    # Admin may explicitly opt in to loopback/private, but link-local/metadata stays blocked.
    seen_hosts: list[str] = []

    def local_handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(f"{request.url.host}|{request.headers.get('host')}")
        if request.url.path == "/redirect/models":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})
        return httpx.Response(200, json={"data": [{"id": "local-model"}]})

    env.app.state.provider_setup_transport = httpx.MockTransport(local_handler)
    allowed = env.post(
        "admin",
        "/providers/setup:test",
        json={"base_url": "http://127.0.0.1:11434", "allow_private": True},
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["ok"] is True and allowed.json()["models"] == ["local-model"]
    assert seen_hosts[-1] == "127.0.0.1|127.0.0.1:11434"
    assert allowed.json()["warning"] == "已允許私有/本機位址（admin allow_private）"
    still_blocked = env.post(
        "admin",
        "/providers/setup:test",
        json={"base_url": "http://169.254.169.254", "allow_private": True},
    )
    assert still_blocked.status_code == 422
    assert still_blocked.json()["details"]["reason"] == "link_local_or_metadata"

    # Redirects are never followed and reported distinctly.
    env.app.state.provider_setup_resolver = lambda host, port: ["93.184.216.34"]
    redirect = env.post(
        "admin", "/providers/setup:test", json={"base_url": "http://93.184.216.34/redirect"}
    )
    assert redirect.status_code == 200, redirect.text
    assert redirect.json()["ok"] is False
    assert redirect.json()["error"]["code"] == "redirect_blocked"
    assert len(seen_hosts) == 2  # local allowed request + redirect request only

    # Unresolvable host returns a structured error, not a crash.
    env.app.state.provider_setup_resolver = lambda host, port: []
    dns_fail = env.post(
        "models", "/providers/setup:test", json={"base_url": "https://nx.example/v1"}
    )
    assert dns_fail.status_code == 200
    assert dns_fail.json()["ok"] is False
    assert dns_fail.json()["error"]["code"] == "dns_resolution_failed"
