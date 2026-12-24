# 本地 LLM Strata-compatible provider

本文件說明 Tela Studio 的本地 OpenAI-compatible provider（`StrataProvider`）設定方式。它可連線到本機的 Strata-compatible 服務（host server 或引擎實例），供 `/providers` 自動註冊、翻譯 adapter 與 VLM 影子 runner 使用。

- 程式位置：`backend/app/providers/strata.py`、`backend/app/providers/autoregister.py`、`backend/app/audio_api/translation.py`、`backend/app/reviews/vlm_runner.py`
- 測試：`backend/tests/test_providers_strata.py`（fake HTTP transport，不連真網路）

## 1. 連線設定

| 環境變數 | 預設 | 說明 |
| --- | --- | --- |
| `TELA_STRATA_BASE_URL`（別名 `TELA_STRATA_PROVIDER_URL`／`TELA_PROVIDER_STRATA_BASE_URL`／`TELA_STRATA_URL`） | `http://127.0.0.1:8080/v1` | Strata-compatible 端點。非 loopback／LAN 位址必須顯式設定；明文 HTTP 只應在可信內網使用。 |
| `TELA_STRATA_MODELS` | 無（由 `/v1/models` 動態發現） | 允許的模型清單（逗號分隔）。 |
| `TELA_STRATA_VISION_MODELS` | 無 | 覆寫 vision 模型判定。 |
| `TELA_STRATA_THINK` | 未設定（模型預設） | `false` 送出 `chat_template_kwargs.enable_thinking=false`。 |
| `TELA_STRATA_TIMEOUT` | `60` | 請求逾時秒數（0.1–3600）。 |
| `TELA_STRATA_PROBE_TIMEOUT` | `3` | `/v1/models` 探測逾時秒數。 |
| `TELA_STRATA_RETRIES`／`TELA_STRATA_RETRY_BACKOFF` | `0`／`0.5` | 重試次數與退避秒數。 |
| `TELA_STRATA_INSTANCE_DIR`／`TELA_STRATA_INSTANCE_FILE` | 無 | 可選：讀取最新 native instance JSON 的 `port` 與 `api_key`（金鑰隨模型重啟輪換）。 |

### 金鑰來源（每次請求解析，不寫入日誌或回應）

解析順序：

1. `TELA_STRATA_API_KEY` 環境變數，或 secrets 目錄下的同名檔案（`<data_root>/secrets/<name>`）；
2. `TELA_STRATA_API_KEY_FILE`（純文字或 JSON instance／state 檔）；
3. `TELA_STRATA_STATE_FILE`（JSON 的 `serving.apiKey`）；
4. `TELA_STRATA_INSTANCE_FILE`／`TELA_STRATA_INSTANCE_DIR` 最新 instance JSON 的 `api_key`。

每一種來源都只以 `StrataKeyRef` 持有，`repr()`／錯誤訊息／日誌不輸出金鑰值。

## 2. 自動註冊與使用

- 啟動時 `autoregister` 探測 `TELA_STRATA_BASE_URL` 的 `GET /v1/models`；成功則註冊 `StrataProvider`（`provider_id=strata`），模型動態發現、vision 由 metadata 或 override 判定；失敗只記錄結構化錯誤，不影響其他 provider。
- loopback 與私有 LAN 主機標記 `local=True`，遵循 `local_only`／外送白名單規則；顯式非 loopback 的 `http://` 會記錄明文 HTTP 警告。
- 翻譯 adapter：`TELA_TRANSLATION_ADAPTER_MODE=strata`，模型取 `TELA_TRANSLATION_MODEL` → `TELA_STRATA_MODELS[0]` → `/v1/models` 探測結果。
- VLM 影子 runner：可不設 `TELA_VLM_MODEL`，從 provider registry 或 `/v1/models` 選 vision 模型；純文字模型回 503 `model_not_allowed`。

## 3. 範例

```bash
# 本機 Strata-compatible 服務（預設 loopback 8080）
export TELA_STRATA_BASE_URL=http://127.0.0.1:8080/v1
export TELA_STRATA_API_KEY=<your-local-key>
export TELA_STRATA_MODELS=<model-id>
export TELA_STRATA_THINK=false

# 翻譯使用 Strata（opt-in）
export TELA_TRANSLATION_ADAPTER_MODE=strata
export TELA_TRANSLATION_MODEL=<model-id>
```

若使用 LAN 上的服務，請顯式設定 URL 並自行確保網路加密／可信：

```bash
export TELA_STRATA_BASE_URL=http://<host>:8080/v1
```

## 4. 限制

- 只實作 OpenAI-compatible 表面（`GET /v1/models`、`POST /v1/chat/completions`）；Anthropic `/v1/messages` 原生 adapter 未做。
- 金鑰檔案格式依部署版本可能不同；本 provider 只讀取上述欄位，不管理 Strata 服務本身的生命週期。
- 認證與模型供應仍受 Tela 的 egress／budget／ledger 與 scope 規則約束。
