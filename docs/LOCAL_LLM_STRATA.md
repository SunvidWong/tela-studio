# 本地大模型 Strata 接入 Tela Studio（本地 LLM provider）

- 目标主机：`gpu-host`（`127.0.0.1`），Strata 桌面 + 本地引擎
- 代码位置：`backend/app/providers/strata.py`、`backend/app/providers/autoregister.py`、
  `backend/app/audio_api/translation.py`、`backend/app/reviews/vlm_runner.py`
- 约束：未修改／重启现有 Strata、`strata-desktop`、`StrataClient` 与 `vision-share-proxy`
  服务；未占用 8765／17860／11434；验证使用隔离后端副本、独立 data root 与独立端口，
  验证后已删除临时数据并确认无残留 listener；真实 API key 只从本机配置读取，不写入
  repo、日志、响应或报告。

## 1. Strata 对外推理 API 结论（2026-12-22 现场核实）

### 1.1 正在监听的进程 / 端口

| 端口 | 进程 | 协议 / 说明 |
| --- | --- | --- |
| `0.0.0.0:8080` | `strata-desktop` 子进程 `node host\server\index.mjs`（当前 PID 92740）的 local share listener | **推荐入口**：OpenAI-compatible（`/v1/models`、`/v1/chat/completions`）＋ Anthropic-compatible（`/v1/messages`、`/v1/responses`），鉴权 `state.json` 的 `serving.apiKey`；Mac 直连 `http://127.0.0.1:8080/v1` 实测 200（2026-12-22，`/v1/models` 48.5 ms、chat 531 ms 回「你好，世界。」），gpu-host 本机 `http://127.0.0.1:8080/v1` 也可用；监听 `0.0.0.0`，建议只在可信内网／防火墙放行下使用 |
| `127.0.0.1:8081` | 同一 host server 的主 API | 与 8080 相同的 `/v1` 协议与同一把 `serving.apiKey`，但只监听 loopback（只能 gpu-host 本机访问） |
| `127.0.0.1:8083` | Strata control python（PID 52464）→ `strata.exe`（PID 7200）＋ `strata-vision.exe`（PID 13748） | **当前已载模型 `qwen4-35b-a3b-ultra` 的引擎端口**：OpenAI-compatible `/v1/models`、`/v1/chat/completions`，也支持 Anthropic `/v1/messages`；只监听 loopback；模型 reload 后端口沿用、`api_key` 会轮换 |
| `0.0.0.0:8082` | `<local-llm-root>\Models\vision-share-proxy.mjs`（PID 5212） | **不是 Strata-LAN gateway**；脚本里硬编码 `MODEL_ID=qwen3.8-flash-next-iq3_s`／alias `iq3_s` 且用自己的 `SERVE_KEY`，转发到最新 `native-instances/*.json` 对应引擎端口与 alias；向 8082 发 `iq3_s` 会回 404「not loaded; currently serving qwen4-35b-a3b-ultra」，对当前 `qwen4-35b-a3b-ultra` 不可靠；未使用、未改动 |

`<local-llm-root>\Strata-LAN\gateway.mjs` 当前**没有运行**：`gateway.log` 只有 2026-11-05 一次启动后
`listen EADDRINUSE`；它固定监听 8082（被 `vision-share-proxy.mjs` 占用），且从
`os.homedir()/.strata/data` 读 `state.json` 的 `serving.apiKey`（以 SYSTEM 启动时 homedir
不是 `user` 会读不到）。本次不依赖它，也没有杀／启动任何现有 Strata 服务。

### 1.2 鉴权与模型

- **Host server（8081／8080）**：`state.json` → `serving.apiKey`（`sk-…` 形态，长期稳定，
  模型重启不变）；客户端用 `Authorization: Bearer <key>`（也接受 `x-api-key`）。无 key 或错
  key 回 `401 {"error":"Invalid API key"}`。
- **直接引擎（8083）**：`native-instances/*.json` 中最新且正在运行实例的 `api_key`（`Bearer`）；
  每次模型载入／重启会换新 key，需按最新实例文件跟随。无／错 key 回
  `401 {"error":{"type":"authentication_error","message":"missing or wrong API key"}}`。
- 已载模型：`qwen4-35b-a3b-ultra`（context 524288，`architecture.input_modalities=["text","image"]`
  → 支持视觉输入，`/v1/models` 亦回报 `input_modalities`）。
- `GET /v1/models` 返回 `{"object":"list","data":[{"id":...,"architecture":{"input_modalities":["text","image"]},...}]}`；
  `POST /v1/chat/completions` 为标准 OpenAI 响应，含 `usage.prompt_tokens`／`completion_tokens`，
  以及 `choices[0].message.reasoning_content`（thinking 模型的推理内容，Tela 会解析 `content`
  并把 reasoning 只记为 `thinking_present`／`thinking_chars` metadata）。`response_format:
  {"type":"json_object"}` 已实测可用（host 与 engine 都回纯 JSON）。
- Anthropic `POST /v1/messages` 也在 engine（及 host 路由）可用（实测 HTTP 200、`type=message`）；
  Tela 现有的 provider 层只有 OpenAI-compatible 通用 adapter，本 PR 只接 OpenAI-compatible
  表面，Anthropic 原生 adapter 仍属 P1。

### 1.3 为什么选 host server / 引擎直连而不是 8082

- 8082 被 `vision-share-proxy.mjs` 占用，且硬编码 `iq3_s`，不是稳定通用入口；不抢占、不改它。
- **默认推荐 8080**：host server 的 local share 在 `0.0.0.0:8080` 监听，Mac 等 LAN 客户端可
  直接访问 `http://127.0.0.1:8080/v1`，gpu-host 本机可用 `http://127.0.0.1:8080/v1`；
  鉴权是 `state.json` 的 `serving.apiKey`（长期稳定，模型重启不变），模型由 `/v1/models`
  动态返回当前已载 id（现在是 `qwen4-35b-a3b-ultra`，不要写死 `iq3_s`）。
- 8081（host 主 API）与 8083（引擎）都随 `strata-desktop` 常驻、均只绑 loopback；8081 与
  8080 同协议同 key，适合 gpu-host 本机；8083 鉴权是实例文件的轮换 key，需要绕开 host
  层时用 8083＋`TELA_STRATA_INSTANCE_DIR` 自动跟随端口与 key。

## 2. Tela 侧接入

### 2.1 新增 provider：`StrataProvider`（`app/providers/strata.py`）

- 继承 `OpenAICompatibleProvider`，`provider_id="strata"`，`kind="StrataProvider"`；
  请求走 `GET /v1/models`、`POST /v1/chat/completions`，支持 JSON `response_format` 与图片
  `image_url`（manifest 里的每帧转 data URI）。
- 默认 base URL `http://127.0.0.1:8080/v1`（可用 `TELA_STRATA_BASE_URL` 覆盖为
  `http://127.0.0.1:8080/v1` 或引擎 `http://127.0.0.1:8083/v1`）；启动注册时从
  `/v1/models` 动态发现当前模型 id（也可用 `TELA_STRATA_MODELS` 指定 allowlist），不写死
  `iq3_s` 或任何单一模型名。
- `local` 判定：loopback、`localhost`/`*.local`、私有 LAN（`ipaddress.is_private`，如
  `127.0.0.1`）、link-local、unspecified 都视为本地（`is_lan_or_loopback_host`）；公网
  host 为 `local=False`。`0.0.0.0`／`::`／`*` 等 bind-any host 自动映射 `127.0.0.1`。
  这样 `local_only` 与出站闸门对 Strata 走和 Ollama 一样的本地分支：
  - 翻译 adapter `TELA_TRANSLATION_LOCAL_ONLY=1`（持久化 `dialogue.translate` route
    `local_only=true` 同理）下，Strata 在 loopback/LAN 地址不需要 `TELA_TRANSLATION_ALLOW_ONLINE`；
  - VLM runner `TELA_VLM_PROVIDER=strata` + `TELA_VLM_MODEL=…` 在 `local_only` route 下无需
    `TELA_VLM_ALLOW_ONLINE`；公网 URL 仍受既有 egress 闸门限制。
- 凭据解析 `StrataKeyRef`（每次请求重新解析，key 轮换无需重启 Tela），优先级：
  1. `TELA_STRATA_API_KEY_ENV` 指定名称的 secret（默认 `TELA_STRATA_API_KEY`；先读 env，再读
     Tela secrets 目录 `<tela-root>\secrets\<name>`，沿用 `SecretRef`）；
  2. `TELA_STRATA_API_KEY_FILE`：纯文本 key 文件，或 JSON 文件（含 `api_key` 或
     `serving.apiKey`）；
  3. `TELA_STRATA_STATE_FILE`：Strata `state.json` → `serving.apiKey`；
  4. `TELA_STRATA_INSTANCE_FILE`：`native-instances/<id>.json` → `api_key`；
  5. `TELA_STRATA_INSTANCE_DIR`（别名 `TELA_STRATA_INSTANCES_DIR`）：按 mtime 取最新且含
     `port`＋`api_key` 的 `*.json`（跳过坏文件），同时若没有显式 base URL，就用该实例的
     `port` 推导 `http://127.0.0.1:<port>`。
  错误信息只写「missing or invalid Strata API key」；`GET /providers` 的 registration entry
  只暴露 `api_key_source` 类别（`env:…`／`file:TELA_STRATA_STATE_FILE`／`dir:TELA_STRATA_INSTANCE_DIR`），
  不包含 key 值。

### 2.2 开机自动注册（`autoregister.py` → `ProviderRuntime.auto_register`）

- 只要有任一 `TELA_STRATA_*` 配置（URL／key 来源／models 等）就会在启动探测时注册
  `strata`（`TELA_PROVIDER_AUTOREGISTER=off` 仍可全局停用）。
- 探测：`GET <base>/v1/models`（`TELA_STRATA_PROBE_TIMEOUT`，默认 3s），解析 model id；
  若设 `TELA_STRATA_MODELS` 则只保留探测到的 allowlist 模型（全不可用时报错，不注册）；
  vision 模型默认由 `/v1/models` 的 `architecture.input_modalities`／`modalities`／
  `capabilities`／`meta` 判定（当前 qwen4 自动识别为 vision），可用
  `TELA_STRATA_VISION_MODELS` 覆盖。
- 失败（缺 key／不可达／超时／HTTP 401／坏列表／allowlist 不匹配）全部 graceful：不抛异常，
  不注册，只在 `GET /providers.registration.entries[]` 记 `ok=false`＋`error`，错误不含密钥。
- 注册后 `GET /api/v1/providers` 可见 `strata`（`local`、`models`、`ok`），
  `GET /providers/strata/models`、`POST /providers/strata/test` 可用。

### 2.3 翻译 / VLM 指定到 Strata

- **翻译**：`TELA_TRANSLATION_ADAPTER_MODE=strata`（`Settings.translation_adapter_mode` 或
  YAML `adapters:` 亦可）。模型取 `TELA_TRANSLATION_MODEL`，未设时回退
  `TELA_STRATA_MODELS` 第一个模型；endpoint / key / timeout / retries 复用
  `TELA_STRATA_*`，`TELA_TRANSLATION_TIMEOUT` 可覆盖单次 timeout。翻译请求带
  `response_format={"type":"json_object"}`，结果 `provider=strata`、
  `adapter_mode=strata`、`placeholder=false`；loopback / 私有 LAN endpoint 走本地分支，
  公网 endpoint 仍需 `TELA_TRANSLATION_ALLOW_ONLINE=1`／`TELA_AUDIO_ALLOW_ONLINE=1`。
- **VLM**：`LazyVlmRunner._construct_provider("strata", model)` 会用 `TELA_STRATA_*` 构造
  `StrataProvider(vision_models=[model])`；若已开机自动注册则直接用 registry 里的实例。
  `TELA_VLM_PROVIDER=strata`＋`TELA_VLM_MODEL=qwen4-35b-a3b-ultra` 即可把 `review.vlm` 指向
  Strata（本地地址在 `local_only` route 下放行，无需 `TELA_VLM_ALLOW_ONLINE`）。
- 其他经 `ProviderRouter` 的任务（prompt／agent 等）可在 `model-routes` 里把 `provider`
  设为 `strata`、`model` 设为 `qwen4-35b-a3b-ultra`；`strata` 为本地 provider，受
  `local_only` 保护但不要求线上外送白名单。

### 2.4 环境变量一览

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `TELA_STRATA_BASE_URL`（别名 `TELA_STRATA_PROVIDER_URL`／`TELA_PROVIDER_STRATA_BASE_URL`／`TELA_STRATA_URL`） | `http://127.0.0.1:8080/v1`（host local share）；若设 `TELA_STRATA_INSTANCE_DIR`／`_INSTANCE_FILE` 且未设 URL，则用最新实例的 `port` 推导 `http://127.0.0.1:<port>` | Strata endpoint；带不带 `/v1` 均可（provider 自动补 `/v1`）；`0.0.0.0`／`::` 映射 `127.0.0.1`；不允许 userinfo／query／fragment；gpu-host 本机可设 `http://127.0.0.1:8080/v1` |
| `TELA_STRATA_API_KEY_ENV` | `TELA_STRATA_API_KEY` | secret 名称（env 或 `<tela-root>\secrets\<name>`） |
| `TELA_STRATA_API_KEY_FILE` | 无 | 纯文本 key 或 JSON（`api_key`／`serving.apiKey`） |
| `TELA_STRATA_STATE_FILE` | 无 | Strata `state.json`，读 `serving.apiKey` |
| `TELA_STRATA_INSTANCE_DIR`（别名 `TELA_STRATA_INSTANCES_DIR`）／`TELA_STRATA_INSTANCE_FILE` | 无 | 读最新 native instance 的 `api_key`（并可推导 port）；每次请求重读，模型重启换 key 无需重启 Tela |
| `TELA_STRATA_MODELS` | 无（用探测到的全部模型） | 逗号分隔 allowlist；探测不到会 graceful 失败 |
| `TELA_STRATA_VISION_MODELS` | 自动判定 | 逗号分隔 vision allowlist（只保留在 models 内者） |
| `TELA_STRATA_PROBE_TIMEOUT` | `3` | 启动 `/v1/models` 探测 timeout（0.1–30s） |
| `TELA_STRATA_TIMEOUT`／`TELA_STRATA_RETRIES`／`TELA_STRATA_RETRY_BACKOFF` | `60`／`0`／`0.5` | chat timeout（0.1–3600s）、重试 0–10（沿用 `HttpProvider`：POST 只重试连线和 502/503）、退避基数 0–60s |
| `TELA_TRANSLATION_ADAPTER_MODE=strata`／`TELA_TRANSLATION_MODEL`／`TELA_TRANSLATION_TIMEOUT` | `mock`／回退 `TELA_STRATA_MODELS[0]`／`TELA_STRATA_TIMEOUT` | 翻译改走 Strata |

### 2.5 推荐配置

方式 A（推荐；gpu-host 本机后端 + 8080 + `state.json` 稳定 key；不设 `TELA_STRATA_MODELS`，
模型启动时由 `/v1/models` 动态发现）：

```powershell
# 默认 URL 已是 http://127.0.0.1:8080/v1；本机也可显式设 127.0.0.1:8080
$env:TELA_STRATA_BASE_URL   = 'http://127.0.0.1:8080/v1'
$env:TELA_STRATA_STATE_FILE = 'C:\Users\user\.strata\data\state.json'
# 可选 allowlist（未设则动态发现当前已载模型）：$env:TELA_STRATA_MODELS = 'qwen4-35b-a3b-ultra'
$env:TELA_TRANSLATION_ADAPTER_MODE = 'strata'
$env:TELA_TRANSLATION_MODEL = 'qwen4-35b-a3b-ultra'
```

方式 A2（Mac 等远程后端；默认 8080 + key 放 env 或本地 key/JSON 文件，不要把 key 写进 repo）：

```powershell
$env:TELA_STRATA_BASE_URL = 'http://127.0.0.1:8080/v1'   # 也是默认值，可省略
$env:TELA_STRATA_API_KEY  = '<127.0.0.1 的 state.json 的 serving.apiKey>'
# 或用本地文件（纯文本，或复制过来的 state.json / 仅含 serving.apiKey 的 JSON）：
# $env:TELA_STRATA_API_KEY_FILE = 'C:\secure\strata-state.json'
$env:TELA_TRANSLATION_ADAPTER_MODE = 'strata'
$env:TELA_TRANSLATION_MODEL = 'qwen4-35b-a3b-ultra'
```

方式 B（直接引擎 `127.0.0.1:8083`，端口＋key 自动跟随，无显式 URL）：

```powershell
$env:TELA_STRATA_INSTANCE_DIR = 'C:\Users\user\.strata\data\native-instances'
$env:TELA_STRATA_MODELS       = 'qwen4-35b-a3b-ultra'
$env:TELA_TRANSLATION_ADAPTER_MODE = 'strata'
$env:TELA_TRANSLATION_MODEL   = 'qwen4-35b-a3b-ultra'
```

方式 C（gpu-host 上手动把 key 放 Tela secrets 目录，或用实例目录跟随轮换 key）：

```powershell
$env:TELA_STRATA_STATE_FILE = 'C:\Users\user\.strata\data\state.json'
# 或 $env:TELA_STRATA_INSTANCE_DIR = 'C:\Users\user\.strata\data\native-instances'
# 或把 key 写入 <tela-root>\secrets\TELA_STRATA_API_KEY（不要提交到 repo）
```

> 跨机访问：`8080` local share 监听 `0.0.0.0`，Mac 直连 `http://127.0.0.1:8080/v1` 已实测
> 200（需 gpu-host 防火墙放行；`state.serving.shareOnStart=true` 时启用）。`8081` 与引擎
> `8083` 只绑 `127.0.0.1`，只能 gpu-host 本机访问。远程后端无法读 gpu-host 上的
> `state.json` 路径，key 要走 `TELA_STRATA_API_KEY`／`TELA_STRATA_API_KEY_FILE`（不要把 key
> 提交到 repo）。不要暴露到公网；`StrataProvider` 对 `127.0.0.1` 等私有 LAN 地址标
> `local=True`，公网地址仍会触发线上外送闸门。

## 3. 验证

### 3.1 自动化测试（fake transport，无真实网络）

新增 `backend/tests/test_providers_strata.py`，覆盖：

- `StrataProvider`：`/v1/models`／`/v1/chat/completions`、Bearer 头、`response_format`、PNG
  帧转 data URI、usage／model snapshot／request_id、`reasoning_content` metadata、
  loopback／私有 LAN `local=True`、公网 `local=False`、bind-any 地址正规化；
- `StrataKeyRef`：env→secrets 文件→key file→state.json→instance file/dir 的优先级、
  最新实例选择跳过坏文件、key 轮换后下一次请求自动跟随、错误去敏／repr 不含 key；
- 自动注册：state.json 配置成功并自动识别 vision、`GET /providers` 可见且不含 key、
  默认 URL `http://127.0.0.1:8080/v1` 且未设 `TELA_STRATA_MODELS` 时从 `/v1/models`
  动态发现模型、instance dir 推导端口并轮换 key、allowlist 不匹配／401／不可达／超时／
  坏列表／缺 key 全部 graceful、公网 host `local=False`；
- 翻译：`TELA_TRANSLATION_ADAPTER_MODE=strata` 在私有 LAN endpoint 且
  `TELA_TRANSLATION_LOCAL_ONLY=1`、未设 `ALLOW_ONLINE` 时可直接翻译；公网 endpoint 403
  `adapter_egress_blocked`，设 `TELA_TRANSLATION_ALLOW_ONLINE=1` 后成功；无模型回
  `UnconfiguredTranslator`；
- VLM：`LazyVlmRunner._construct_provider("strata", model)` 返回本地 `StrataProvider`，
  在 `local_only=True` route 下可被 `RouteResolver` 选出；
- 公共测试隔离：`backend/tests/conftest.py` autouse fixture 清理所有 `TELA_STRATA_*` env。

### 3.2 验证命令（gpu-host）

```powershell
. '<tela-root>\scripts\windows\env.ps1' -Quiet
Set-Location '<tela-root>\app\backend'
$py = '<tela-root>\app\.venv\Scripts\python.exe'
& $py -m ruff check .
& $py -m pytest -q

# 启动后端（示例：现有部署或隔离副本）后：
$h = @{ Authorization = 'Bearer <tela-api-key>' }
Invoke-RestMethod 'http://127.0.0.1:17860/api/v1/providers' -Headers $h |
  ConvertTo-Json -Depth 8
Invoke-RestMethod -Method Post 'http://127.0.0.1:17860/api/v1/providers/strata/test' -Headers $h
Invoke-RestMethod -Method Post 'http://127.0.0.1:17860/api/v1/audio/translate' -Headers $h `
  -ContentType 'application/json; charset=utf-8' `
  -Body ([Text.Encoding]::UTF8.GetBytes('{"texts":["Hello, world!"],"target_language":"zh","source_language":"en"}'))
```

`GET /api/v1/providers` 应看到 `strata`：`kind="StrataProvider"`、`local=true`、
`models=["qwen4-35b-a3b-ultra"]`，以及 `registration.entries[]` 中
`id="strata"`、`registered=true`、`ok=true`、`api_key_source` 为 `file:TELA_STRATA_STATE_FILE`、
`file:TELA_STRATA_API_KEY_FILE`、`env:TELA_STRATA_API_KEY` 或 `dir:TELA_STRATA_INSTANCE_DIR`
（不含 key 值）。

### 3.3 真跑结果（2026-12-22，gpu-host 隔离副本）

隔离环境：分支 `backend` 复制到 `<tela-root>\temp\strata-llm\repo`，每次验证独立
data root（`...\temp\strata-llm\data-run1`／`data-run2`／`data-run3`）与独立端口
`18439`／`18440`／`18441`；用部署
venv Python 3.14.7 起真 uvicorn，`provision` 建临时 admin/reader key；未占用
8765／17860／11434，未改部署 app 与任何 Strata 进程；跑完已停 uvicorn 并确认 18439／18440
无 listener、Strata 进程 PID 不变；结果文件里的 key 泄漏检查为 `secret_leaked=false`。

**Run 1（方式 A：host server 8081＋`state.json` 稳定 key；`TELA_TRANSLATION_LOCAL_ONLY=1`，未设 `ALLOW_ONLINE`）**

| 请求 | 结果 |
| --- | --- |
| `GET /api/v1/providers` | 200、135.4 ms；`providers=[fake, strata]`；`strata`：`kind=StrataProvider`、`local=true`、`models=["qwen4-35b-a3b-ultra"]`；`registration` `ran=true`、`duration_ms=88.4`；entry `source=env:TELA_STRATA_BASE_URL`、`registered=true`、`ok=true`、`models/vision_models=["qwen4-35b-a3b-ultra"]`、`discovered_models=["qwen4-35b-a3b-ultra"]`、`api_key_source=file:TELA_STRATA_STATE_FILE`、探测 88.18 ms |
| `GET /api/v1/providers/strata/models` | 200、65.4 ms；`ok=true`、`models=["qwen4-35b-a3b-ultra"]` |
| `POST /api/v1/providers/strata/test` | 200、43.5 ms；`ok=true`、`latency_ms=16.545` |
| `POST /api/v1/audio/translate`（en→zh，3 句） | **200、1.356 s**；`provider=strata`、`model=qwen4-35b-a3b-ultra`、`model_snapshot=qwen4-35b-a3b-ultra`、`placeholder=false`、`adapter_mode=strata`、`batches=1`、`usage=237 input/100 output`、`request_id=chatcmpl-ef409f9421094ba4abf5fed5`；译文：`Hello, world!`→`大家好！`、`Look! A little starfish.`→`看！一只小海星。`、`Say it with me! Starfish!`→`跟我一起说！海星！` |

**Run 2（方式 B：直接引擎 `127.0.0.1:8083`，`TELA_STRATA_INSTANCE_DIR` 推导 port＋动态 key）**

| 请求 | 结果 |
| --- | --- |
| `GET /api/v1/providers` | 200、158.4 ms；`strata` 已注册、`local=true`；entry `source=env:TELA_STRATA_INSTANCE_DIR`、`api_key_source=dir:TELA_STRATA_INSTANCE_DIR`、`registered=true`、`ok=true`、`models/vision_models=["qwen4-35b-a3b-ultra"]`、探测 95.7 ms |
| `GET /api/v1/providers/strata/models` | 200、52.4 ms；`models=["qwen4-35b-a3b-ultra"]` |
| `POST /api/v1/providers/strata/test` | 200、53.3 ms；`ok=true`、`latency_ms=26.309` |
| `POST /api/v1/audio/translate`（en→zh，3 句） | **200、1.336 s**；`provider=strata`、`model=qwen4-35b-a3b-ultra`、`placeholder=false`、`adapter_mode=strata`、`usage=237 input/255 output`（含 reasoning tokens）、`request_id=chatcmpl-df125fe79f2043fe996e6a0e`；译文：`大家好!`、`看!一只小海星。`、`跟我一起说!海星!` |

**Run 3（对齐情报后的默认配置：不设 `TELA_STRATA_BASE_URL`／`TELA_STRATA_MODELS`，默认 8080 + `TELA_STRATA_STATE_FILE` + 动态发现模型；`TELA_TRANSLATION_LOCAL_ONLY=1`、未设 `ALLOW_ONLINE`）**

| 请求 | 结果 |
| --- | --- |
| `GET /api/v1/providers` | 200、144.5 ms；`strata`：`kind=StrataProvider`、`local=true`、`models=["qwen4-35b-a3b-ultra"]`；entry `source=env:TELA_STRATA_STATE_FILE`、`api_key_source=file:TELA_STRATA_STATE_FILE`、`registered=true`、`ok=true`、`discovered_models=["qwen4-35b-a3b-ultra"]`、`vision_models=["qwen4-35b-a3b-ultra"]`、探测 109.2 ms（走默认 `http://127.0.0.1:8080/v1`，模型由 `/v1/models` 动态发现） |
| `GET /api/v1/providers/strata/models` | 200、83.7 ms；`models=["qwen4-35b-a3b-ultra"]` |
| `POST /api/v1/providers/strata/test` | 200、42.5 ms；`ok=true`、`latency_ms=16.735` |
| `POST /api/v1/audio/translate`（en→zh，3 句） | **200、1.473 s**；`provider=strata`、`model=qwen4-35b-a3b-ultra`、`placeholder=false`、`adapter_mode=strata`、`usage=237 input/118 output`、`request_id=chatcmpl-74ce81e8837d4a1a9f5a8b7a`；译文：`你好，世界！`、`看！一只小海星。`、`跟我一起说！海星！` |

**基础协议探针（直接对引擎／host，未改任何 Strata 配置）**

| 请求 | 结果 |
| --- | --- |
| `GET 127.0.0.1:8083/v1/models`（实例 `api_key`） | 200、64 ms；`qwen4-35b-a3b-ultra`、`input_modalities=["text","image"]`、context 524288 |
| 同上不带 key | 401 `missing or wrong API key` |
| `POST 127.0.0.1:8083/v1/chat/completions` 中文最小请求 | 200；`content` 返回中文（thinking 通过 `reasoning_content` 返回） |
| 同上英文最小请求 | 200、6.17 s；`content="Hello, world."` |
| 同上 `response_format={"type":"json_object"}` | 200、0.58 s；`{"translations":["你好，世界！"]}` |
| `POST 127.0.0.1:8083/v1/messages`（Anthropic 表面） | 200、0.29 s；`type=message`（返回 thinking block；Tela 不使用此表面） |
| `GET 127.0.0.1:8081/v1/models`（`state.json` `serving.apiKey`） | 200、97 ms；`qwen4-35b-a3b-ultra` |
| `POST 127.0.0.1:8081/v1/chat/completions` | 200、4.35 s；`content="Hi there! 👋"` |
| 同上 `response_format=json_object` | 200、0.97 s；`{"translations":["你好，世界！"]}` |
| `GET 127.0.0.1:8080/v1/models` | 200、10 ms；同 8081 |
| `GET http://127.0.0.1:8080/v1/models`（Mac 直连） | 200、48.5 ms；`qwen4-35b-a3b-ultra` |
| `POST http://127.0.0.1:8080/v1/chat/completions`（Mac 直连，中文） | 200、531 ms；`content="你好，世界。"`（未打印 body／key） |
| `GET http://127.0.0.1:8080/v1/models`（gpu-host 本机走 LAN IP） | 200（382 bytes，走 0.0.0.0 监听） |
| host / engine 错 key 或空 key | 401 |
| `<local-llm-root>\Strata-LAN\gateway.mjs` | 未运行；`gateway.log` 最后一次为 `listen EADDRINUSE`（8082 被 `vision-share-proxy.mjs` 占用） |

## 4. 遗留 / 后续建议

- `scripts/windows/env.ps1` **未改**（避免未经确认改部署环境默认）；默认 URL 已是 8080，
  若要让 gpu-host 默认启用 Strata，可在 `$featureMap` 只加
  `TELA_STRATA_STATE_FILE=C:\Users\user\.strata\data\state.json`（模型由 `/v1/models`
  动态发现，无需写死 `TELA_STRATA_MODELS`；也可加 `TELA_STRATA_BASE_URL=http://127.0.0.1:8080/v1`），
  翻译再由独立环境决定是否加 `TELA_TRANSLATION_ADAPTER_MODE=strata`／`TELA_TRANSLATION_MODEL`。
- `<local-llm-root>\Models\vision-share-proxy.mjs` 仍硬编码 `qwen3.8-flash-next-iq3_s`／`iq3_s`；当前
  引擎载入 `qwen4-35b-a3b-ultra` 时它不可用。未改它；若以后要对外共享当前模型，应改为从
  `/v1/models` 动态取 id/alias 或由维护者更新。
- `<local-llm-root>\Strata-LAN\gateway.mjs` 若要恢复，需要换端口（8082 被占）、修正 SYSTEM
  homedir 下的 `state.json` 读取，并备份配置；本次不需要也不建议同时启用，避免双入口混淆。
- Anthropic `/v1/messages` 原生 adapter 未做（Tela provider 层目前只有 OpenAI-compatible
  通用 adapter，规划列 P1）；Strata 的 Anthropic 表面已确认可用，未来需要时可复用同一
  鉴权／KeyRef。
- Strata 默认开启 thinking，会消耗输出 token（qwen4 引擎侧 usage 含 reasoning tokens）；
  翻译目前依赖 `response_format=json_object` 直接出 JSON（实测 1.3–1.4 s／3 句），长文本或
  关闭 thinking 的参数如需可后续透传（Strata 请求体未验证关闭 thinking 的字段，未贸然加）。
- 仅本机／可信 LAN：8081 与 8083 只绑 loopback；LAN 暴露需自行确认 8080 共享／防火墙与
  `state.serving` 策略，勿暴露公网。
