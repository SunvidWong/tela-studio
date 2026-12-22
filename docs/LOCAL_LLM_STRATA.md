# 本地大模型 Strata 接入 Tela Studio（本地 LLM provider）

- 目标主机：`gpu-host`（地址由部署环境决定，下文以 `<gpu-host-ip>` 表示），Strata 桌面 + 本地引擎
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
| `0.0.0.0:8080` | `strata-desktop` 子进程 `node host\server\index.mjs` 的 local share listener | **默认入口（仅 loopback）**：OpenAI-compatible（`/v1/models`、`/v1/chat/completions`）＋ Anthropic-compatible（`/v1/messages`、`/v1/responses`），鉴权 `state.json` 的 `serving.apiKey`；provider 默认连 `http://127.0.0.1:8080/v1`。host 虽监听 `0.0.0.0`，但跨机必须**显式**设 `TELA_STRATA_BASE_URL=http://<gpu-host-ip>:8080/v1`；**明文 LAN 风险**：HTTP 会把 key 与业务内容明文发到内网，只在可信内网／防火墙下使用（自动注册 entry 会带 `warning="plaintext HTTP to non-loopback Strata host"`） |
| `127.0.0.1:8081` | 同一 host server 的主 API | 与 8080 相同的 `/v1` 协议与同一把 `serving.apiKey`，只监听 loopback（gpu-host 本机） |
| `127.0.0.1:8083` | Strata control python → `strata.exe` ＋ `strata-vision.exe` | **当前已载模型 `qwen4-35b-a3b-ultra` 的引擎端口**：OpenAI-compatible `/v1/models`、`/v1/chat/completions`，也支持 Anthropic `/v1/messages`；只监听 loopback；模型 reload 后端口沿用、`api_key` 会轮换 |
| `0.0.0.0:8082` | `<local-llm-root>\Models\vision-share-proxy.mjs` | **不是 Strata-LAN gateway**；脚本里硬编码 `MODEL_ID=qwen3.8-flash-next-iq3_s`／alias `iq3_s` 且用自己的 `SERVE_KEY`，转发到最新 `native-instances/*.json` 对应引擎端口与 alias；向 8082 发 `iq3_s` 会回 404「not loaded; currently serving qwen4-35b-a3b-ultra」，对当前 `qwen4-35b-a3b-ultra` 不可靠；未使用、未改动 |

`<local-llm-root>\Strata-LAN\gateway.mjs` 当前**没有运行**：`gateway.log` 只有一次启动后
`listen EADDRINUSE`；它固定监听 8082（被 `vision-share-proxy.mjs` 占用），且从
`os.homedir()/.strata/data` 读 `state.json` 的 `serving.apiKey`（以 SYSTEM 启动时 homedir
不是实际用户会读不到）。本次不依赖它，也没有杀／启动任何现有 Strata 服务。

### 1.2 鉴权与模型

- **Host server（8081／8080）**：`state.json` → `serving.apiKey`（长期稳定，模型重启不变）；
  客户端用 `Authorization: Bearer <key>`（也接受 `x-api-key`）。无 key 或错 key 回
  `401 {"error":"Invalid API key"}`。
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
- thinking 关闭：实测 host 8080 接受 `chat_template_kwargs: {"enable_thinking": false}`
  （或 `reasoning_effort: "none"`），回 `reasoning_content` 缺失且 `reasoning_tokens=0`；
  Tela 提供 `TELA_STRATA_THINK=false` 透传该字段（默认不送，保持模型默认 thinking）。
- Anthropic `POST /v1/messages` 也在 engine（及 host 路由）可用（实测 HTTP 200、`type=message`）；
  Tela 现有的 provider 层只有 OpenAI-compatible 通用 adapter，本 PR 只接 OpenAI-compatible
  表面，Anthropic 原生 adapter 仍属 P1。

### 1.3 为什么选 host server / 引擎直连而不是 8082

- 8082 被 `vision-share-proxy.mjs` 占用，且硬编码 `iq3_s`，不是稳定通用入口；不抢占、不改它。
- **默认推荐（仅 loopback）**：provider 默认连 `http://127.0.0.1:8080/v1`（gpu-host 本机），
  不会默认把 key／内容发到 LAN；鉴权是 `state.json` 的 `serving.apiKey`（长期稳定），模型由
  `/v1/models` 动态返回当前已载 id（现在是 `qwen4-35b-a3b-ultra`，不要写死 `iq3_s`）。
- **跨机 LAN（显式 opt-in）**：远程后端必须显式设
  `TELA_STRATA_BASE_URL=http://<gpu-host-ip>:8080/v1` 才走 LAN；host local share 监听
  `0.0.0.0:8080`，需防火墙放行且只在可信内网使用。**明文 HTTP 风险**：key 与翻译/VLM 内容在
  LAN 明文传输；优先 HTTPS 反向代理；自动注册 entry 会带
  `warning="plaintext HTTP to non-loopback Strata host"`。
- 8081（host 主 API）与 8083（引擎）都只绑 loopback；8081 与 8080 同协议同 key，适合
  gpu-host 本机；8083 鉴权是实例文件的轮换 key，需要绕开 host 层时用 8083＋
  `TELA_STRATA_INSTANCE_DIR` 自动跟随端口与 key。

## 2. Tela 侧接入

### 2.1 新增 provider：`StrataProvider`（`app/providers/strata.py`）

- 继承 `OpenAICompatibleProvider`，`provider_id="strata"`，`kind="StrataProvider"`；
  请求走 `GET /v1/models`、`POST /v1/chat/completions`，支持 JSON `response_format` 与图片
  `image_url`（manifest 里的每帧转 data URI）。
- 默认 base URL `http://127.0.0.1:8080/v1`（loopback）；可用 `TELA_STRATA_BASE_URL` 覆盖为
  `http://127.0.0.1:8083/v1`（引擎）或显式 LAN/HTTPS 地址；启动注册时从 `/v1/models`
  动态发现当前模型 id（也可用 `TELA_STRATA_MODELS` 指定 allowlist），不写死 `iq3_s` 或任何
  单一模型名。
- `local` 判定：loopback、`localhost`/`*.local`、私有 LAN（`ipaddress.is_private`）、
  link-local、unspecified 都视为本地（共享 helper `providers/_http.is_local_host`，与
  `audio_api.is_local_endpoint` 单一实现）；公网 host 为 `local=False`，仍受现有 egress 门禁
  约束。`0.0.0.0`／`::`／`*` 等 bind-any host 自动映射 `127.0.0.1`。注意：显式设置的私有 LAN
  地址仍会被当作本地（`local_only` 可放行），这是为可信内网设计；默认 loopback 保证不显式
  配置 URL 就不会发往 LAN。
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
  `describe()` 与实际解析顺序一致（同样先尝试 secret，再按文件来源显示）；错误信息只写
  「missing or invalid Strata API key」；`GET /providers` 的 registration entry 只暴露
  `api_key_source` 类别（`env:…`／`secret:…`／`file:TELA_STRATA_STATE_FILE`／`dir:TELA_STRATA_INSTANCE_DIR`），
  不包含 key 值。
- `TELA_STRATA_THINK`（可选 bool）：设为 `false`（或 `true`）时请求带
  `chat_template_kwargs: {"enable_thinking": false|true}`；未设不送字段。翻译 adapter 也可通过
  `TELA_STRATA_THINK=false` 关闭 thinking（实测 3 句翻译 usage 输出从 ~118 降到 32 tokens）。

### 2.2 开机自动注册（`autoregister.py` → `ProviderRuntime.auto_register`）

- 只要有任一 `TELA_STRATA_*` 配置（URL／key 来源／models 等）就会在启动探测时注册
  `strata`（`TELA_PROVIDER_AUTOREGISTER=off` 仍可全局停用）。PR #107 后续在本分支
  `tela-strata-env` 把 `TELA_STRATA_STATE_FILE`／`TELA_STRATA_THINK`／`TELA_STRATA_TIMEOUT`
  写进 `scripts/windows/env.ps1` 的 `$featureMap`，因此 gpu-host 以 dot-source 套用
  `env.ps1` 后默认即具备可注册配置（`TELA_TRANSLATION_ADAPTER_MODE` 仍未预设）。
- 探测：`GET <base>/v1/models`（`TELA_STRATA_PROBE_TIMEOUT`，默认 3s），解析 model id；
  若设 `TELA_STRATA_MODELS` 则只保留探测到的 allowlist 模型（全不可用时报错，不注册），
  未设则使用探测到的全部模型（动态发现）；vision 模型默认由 `/v1/models` 的
  `architecture.input_modalities`／`modalities`／`capabilities`／`meta` 判定（当前 qwen4 自动
  识别为 vision），可用 `TELA_STRATA_VISION_MODELS` 覆盖。
- 失败（缺 key／不可达／超时／HTTP 401／坏列表／allowlist 不匹配）全部 graceful：不抛异常，
  不注册，只在 `GET /providers.registration.entries[]` 记 `ok=false`＋`error`，错误不含密钥。
- 非 loopback 且 `http://` 的显式 endpoint 会在 entry 增加
  `warning="plaintext HTTP to non-loopback Strata host"`（loopback 无 warning）。
- 注册后 `GET /api/v1/providers` 可见 `strata`（`local`、`models`、`ok`），
  `GET /providers/strata/models`、`POST /providers/strata/test` 可用。

### 2.3 翻译 / VLM 指定到 Strata（动态模型）

- **翻译**：`TELA_TRANSLATION_ADAPTER_MODE=strata`（`Settings.translation_adapter_mode` 或
  YAML `adapters:` 亦可）。模型解析顺序：`TELA_TRANSLATION_MODEL` →
  `TELA_STRATA_MODELS[0]` → 构建 adapter 时 probe `GET /v1/models` 取第一个可用模型（未设任何
  模型 env 也能翻译，跟随当前已载模型）；provider_id 固定 `strata`（不读
  `TELA_TRANSLATION_PROVIDER`，避免被其他模式的 provider id 污染）。endpoint / key / timeout /
  retries 复用 `TELA_STRATA_*`，`TELA_TRANSLATION_TIMEOUT` 可覆盖单次 timeout；翻译请求带
  `response_format={"type":"json_object"}`，结果 `provider=strata`、`adapter_mode=strata`、
  `placeholder=false`；loopback / 私有 LAN endpoint 走本地分支，公网 endpoint 仍需
  `TELA_TRANSLATION_ALLOW_ONLINE=1`／`TELA_AUDIO_ALLOW_ONLINE=1`。
- **VLM**：`TELA_VLM_PROVIDER=strata` 可不设 `TELA_VLM_MODEL`——优先取 registry 已注册
  `strata` provider 的 `vision_models`（否则 `list_models()[0]`），否则 probe `/v1/models`
  （优先 `vision=True` 的模型）。`_construct_provider("strata", model)` 会用 `/v1/models`
  metadata 交叉核对 vision 能力，只有确认支持图片才声明 `vision_models=[model]`；
  `LazyVlmRunner._build_runner` 只保留 `capabilities(model).vision` 为真的目标，纯文本模型会
  提前以 503 `provider_unavailable`（`reason=model_not_allowed`）拒绝，而不是到上游才报错。
  本地地址在 `local_only` route 下放行，无需 `TELA_VLM_ALLOW_ONLINE`。
- 其他经 `ProviderRouter` 的任务（prompt／agent 等）可在 `model-routes` 里把 `provider`
  设为 `strata`、`model` 设为当前已载模型；`strata` 为本地 provider，受 `local_only` 保护但
  不要求线上外送白名单。

### 2.4 环境变量一览

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `TELA_STRATA_BASE_URL`（别名 `TELA_STRATA_PROVIDER_URL`／`TELA_PROVIDER_STRATA_BASE_URL`／`TELA_STRATA_URL`） | `http://127.0.0.1:8080/v1`（host share loopback）；若设 `TELA_STRATA_INSTANCE_DIR`／`_INSTANCE_FILE` 且未设 URL，则用最新实例的 `port` 推导 `http://127.0.0.1:<port>` | Strata endpoint；带不带 `/v1` 均可（provider 自动补 `/v1`）；`0.0.0.0`／`::` 映射 `127.0.0.1`；不允许 userinfo／query／fragment；LAN 需显式 `http://<gpu-host-ip>:8080/v1`（明文风险）；`scripts/windows/env.ps1` **刻意不预设**（只以注释说明），显式设定才走 LAN |
| `TELA_STRATA_API_KEY_ENV` | `TELA_STRATA_API_KEY` | secret 名称（env 或 `<tela-root>\secrets\<name>`） |
| `TELA_STRATA_API_KEY_FILE` | 无 | 纯文本 key 或 JSON（`api_key`／`serving.apiKey`） |
| `TELA_STRATA_STATE_FILE` | 程式无；`scripts/windows/env.ps1` 预设 `C:\Users\user\.strata\data\state.json` | Strata `state.json`，读 `serving.apiKey`（只读；`env.ps1` 不写 C:） |
| `TELA_STRATA_INSTANCE_DIR`（别名 `TELA_STRATA_INSTANCES_DIR`）／`TELA_STRATA_INSTANCE_FILE` | 无 | 读最新 native instance 的 `api_key`（并可推导 port）；每次请求重读，模型重启换 key 无需重启 Tela |
| `TELA_STRATA_MODELS` | 无（用探测到的全部模型） | 逗号分隔 allowlist；未设即动态发现 |
| `TELA_STRATA_VISION_MODELS` | 自动判定 | 逗号分隔 vision allowlist（只保留在 models 内者） |
| `TELA_STRATA_PROBE_TIMEOUT` | `3` | 启动／动态翻译模型 `/v1/models` 探测 timeout（0.1–30s） |
| `TELA_STRATA_TIMEOUT`／`TELA_STRATA_RETRIES`／`TELA_STRATA_RETRY_BACKOFF` | `60`／`0`／`0.5`（`env.ps1` 亦设 `TELA_STRATA_TIMEOUT=60`） | chat timeout（0.1–3600s）、重试 0–10（沿用 `HttpProvider`：POST 只重试连线和 502/503）、退避基数 0–60s |
| `TELA_STRATA_THINK` | 程式未设（不送字段，模型默认 thinking）；`env.ps1` 预设 `false`（可选，移除即回模型默认） | bool；送 `chat_template_kwargs.enable_thinking`（host 8080 实测可用），翻译／VLM 共用 |
| `TELA_TRANSLATION_ADAPTER_MODE=strata`／`TELA_TRANSLATION_MODEL`／`TELA_TRANSLATION_TIMEOUT` | `mock`／未设（动态：`TELA_STRATA_MODELS[0]` 或 `/v1/models` 第一个）／`TELA_STRATA_TIMEOUT` | 翻译改走 Strata；`TELA_TRANSLATION_MODEL` 仅作显式覆盖 |

### 2.5 推荐配置

gpu-host 以 `. '<tela-root>\scripts\windows\env.ps1'` 套用后，`$featureMap` 已预设
`TELA_STRATA_STATE_FILE=C:\Users\user\.strata\data\state.json`、`TELA_STRATA_THINK=false`、
`TELA_STRATA_TIMEOUT=60`（`TELA_STRATA_BASE_URL` 不预设，维持程式默认 loopback
`http://127.0.0.1:8080/v1`）；`TELA_TRANSLATION_ADAPTER_MODE=strata` 仍需自行显式设定。
以下方式 A 即对应这组默认值（手动列出的 env 可省略）。

方式 A（推荐；gpu-host 本机后端；默认 loopback 8080 + `state.json` 稳定 key；不设任何模型
env，provider 与翻译都动态从 `/v1/models` 取当前模型）：

```powershell
$env:TELA_STRATA_STATE_FILE = '%USERPROFILE%\.strata\data\state.json'
# 默认 URL 即 http://127.0.0.1:8080/v1（也可显式设 TELA_STRATA_BASE_URL）
$env:TELA_TRANSLATION_ADAPTER_MODE = 'strata'
# 可选：关闭 thinking 加速翻译／降低 reasoning token：$env:TELA_STRATA_THINK = 'false'
# 可选：显式模型覆盖 $env:TELA_TRANSLATION_MODEL = '<model-id>'
```

方式 A2（Mac 等远程后端；**必须显式**设 LAN URL；明文 HTTP 风险自负；key 放 env 或本地
key/JSON 文件，不要把 key 写进 repo）：

```powershell
$env:TELA_STRATA_BASE_URL = 'http://<gpu-host-ip>:8080/v1'
$env:TELA_STRATA_API_KEY  = '<gpu-host 的 state.json 的 serving.apiKey>'
# 或用本地文件（纯文本，或复制过来的 state.json / 仅含 serving.apiKey 的 JSON）：
# $env:TELA_STRATA_API_KEY_FILE = 'C:\secure\strata-state.json'
$env:TELA_TRANSLATION_ADAPTER_MODE = 'strata'
```

方式 B（直接引擎 `127.0.0.1:8083`，端口＋key 自动跟随，无显式 URL；模型同样动态发现）：

```powershell
$env:TELA_STRATA_INSTANCE_DIR = '%USERPROFILE%\.strata\data\native-instances'
$env:TELA_TRANSLATION_ADAPTER_MODE = 'strata'
```

方式 C（gpu-host 上手动把 key 放 Tela secrets 目录）：

```powershell
$env:TELA_STRATA_STATE_FILE = '%USERPROFILE%\.strata\data\state.json'
# 或把 key 写入 <tela-root>\secrets\TELA_STRATA_API_KEY（不要提交到 repo）
```

> 跨机访问：代码默认只连 loopback `127.0.0.1:8080`；远程后端必须显式
> `TELA_STRATA_BASE_URL=http://<gpu-host-ip>:8080/v1`（8080 local share 监听 `0.0.0.0`，
> 需 gpu-host 防火墙放行且 `state.serving.shareOnStart=true`）。这是**明文 HTTP**：key 与
> 翻译/VLM 内容会以明文经过内网；只在可信内网使用，优先 HTTPS 反向代理；自动注册 entry 会带
> `warning`。`8081` 与引擎 `8083` 只绑 `127.0.0.1`，只能 gpu-host 本机访问。远程后端
> 无法读 gpu-host 上的 `state.json` 路径，key 要走 `TELA_STRATA_API_KEY`／
> `TELA_STRATA_API_KEY_FILE`。不要把入口暴露到公网；`StrataProvider` 对显式私有 LAN 地址标
> `local=True`，公网地址仍会触发线上外送闸门。

## 3. 验证

### 3.1 自动化测试（fake transport，无真实网络）

新增 `backend/tests/test_providers_strata.py`，覆盖：

- `StrataProvider`：`/v1/models`／`/v1/chat/completions`、Bearer 头、`response_format`、PNG
  帧转 data URI、usage／model snapshot／request_id、`reasoning_content` metadata、
  `TELA_STRATA_THINK=false/true` payload（`chat_template_kwargs.enable_thinking`）、
  loopback／私有 LAN `local=True`、公网 `local=False`、bind-any 地址正规化；
- `StrataKeyRef`：env→secrets 文件→key file→state.json→instance file/dir 的优先级、
  `describe()` 与实际来源一致（secret 文件优先于 state.json）、最新实例选择跳过坏文件、
  key 轮换后下一次请求自动跟随、错误去敏／repr 不含 key；
- 自动注册：默认 loopback `127.0.0.1:8080`（**只设 key、不设 URL 时不向非 loopback 主机
  发请求**）并动态发现模型、state.json 配置成功并自动识别 vision、显式 LAN URL 标
  `local=True` 且 entry 带明文 warning、`GET /providers` 可见且不含 key、instance dir 推导
  端口并轮换 key、allowlist 不匹配／401／不可达／超时／坏列表／缺 key 全部 graceful、公网
  host `local=False`；
- 翻译：`TELA_TRANSLATION_ADAPTER_MODE=strata` 只设 key 与 mode（不设 URL／模型 env）即可在
  loopback 默认 URL 上 probe `/v1/models` 动态取模型并翻译（并带 `TELA_STRATA_THINK=false`）；
  显式 LAN endpoint 且 `TELA_TRANSLATION_LOCAL_ONLY=1`、未设 `ALLOW_ONLINE` 时可直接翻译；
  provider_id 固定 `strata`（忽略 `TELA_TRANSLATION_PROVIDER=dashscope`）；公网 endpoint 403
  `adapter_egress_blocked`，设 `TELA_TRANSLATION_ALLOW_ONLINE=1` 后成功；probe 失败回
  `UnconfiguredTranslator`；
- VLM：`LazyVlmRunner._construct_provider("strata", model)` 用 `/v1/models` metadata 校验
  vision 能力（vision=true 才声明 `vision_models`）；纯文本模型在 `_build_runner` 提前以 503
  `provider_unavailable`／`reason=model_not_allowed` 拒绝；`TELA_VLM_PROVIDER=strata` 不设
  `TELA_VLM_MODEL` 时从 registry 或 `/v1/models` 动态取模型（优先 vision）；
- 公共测试隔离：`backend/tests/conftest.py` autouse fixture 清理所有 `TELA_STRATA_*` env。
- `env.ps1` 校验：`backend/tests/test_core_base.py::test_windows_env_ps1_strata_defaults` 验证
  `scripts/windows/env.ps1` 保留 UTF-8 BOM，`$featureMap` 含
  `TELA_STRATA_STATE_FILE=C:\Users\user\.strata\data\state.json`、`TELA_STRATA_THINK=false`、
  `TELA_STRATA_TIMEOUT=60`，且 `TELA_STRATA_BASE_URL` 没有被预设为有效赋值（仅注释说明）。

### 3.2 验证命令（gpu-host）

```powershell
. '<tela-root>\scripts\windows\env.ps1' -Quiet
# 確認 Strata 預設已注入目前行程（19 個路徑 key 不變；$featureMap 含 TELA_STRATA_*）
$global:TelaWorkbenchFeatureEnv.GetEnumerator() |
  Where-Object { $_.Key -like 'TELA_STRATA_*' } | Sort-Object Key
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
`id="strata"`、`registered=true`、`ok=true`、`api_key_source` 为
`env:TELA_STRATA_API_KEY`／`secret:…`／`file:TELA_STRATA_API_KEY_FILE`／
`file:TELA_STRATA_STATE_FILE` 或 `dir:TELA_STRATA_INSTANCE_DIR`（不含 key 值）；默认 loopback
无 `warning`，显式 LAN HTTP 有 `warning`。

### 3.3 真跑结果（2026-12-22，gpu-host 隔离副本）

隔离环境：分支 `backend` 复制到 `<tela-root>\temp\strata-llm\repo`，每次验证独立
data root（`...\temp\strata-llm\data-run*`）与独立端口 `18439`／`18440`／`18441`／`18442`；用
部署 venv Python 3.14.7 起真 uvicorn，`provision` 建临时 admin/reader key；未占用
8765／17860／11434，未改部署 app 与任何 Strata 进程；跑完已停 uvicorn 并确认无 listener、
Strata 进程不变；结果文件里的 key 泄漏检查为 `secret_leaked=false`。

**Run 4（当前默认配置：只设 `TELA_STRATA_STATE_FILE` + `TELA_TRANSLATION_ADAPTER_MODE=strata` + `TELA_STRATA_THINK=false`；不设 URL／`TELA_STRATA_MODELS`／`TELA_TRANSLATION_MODEL`）**

| 请求 | 结果 |
| --- | --- |
| `GET /api/v1/providers` | 200、162.1 ms；`providers=[fake, strata]`；`strata`：`kind=StrataProvider`、`local=true`、`models=["qwen4-35b-a3b-ultra"]`（实际为 `qwen4-35b-a3b-ultra`）；entry `source=env:TELA_STRATA_STATE_FILE`、`api_key_source=file:TELA_STRATA_STATE_FILE`、`registered=true`、`ok=true`、`discovered_models=["qwen4-35b-a3b-ultra"]`、`vision_models=["qwen4-35b-a3b-ultra"]`、无 `warning`、探测 37.7 ms（默认 `http://127.0.0.1:8080/v1`） |
| `GET /api/v1/providers/strata/models` | 200、78.6 ms；`models=["qwen4-35b-a3b-ultra"]` |
| `POST /api/v1/providers/strata/test` | 200、77.1 ms；`ok=true`、`latency_ms=38.987` |
| `POST /api/v1/audio/translate`（en→zh，3 句） | **200、1.113 s**；`provider=strata`、`model=qwen4-35b-a3b-ultra`、`placeholder=false`、`adapter_mode=strata`、`usage=238 input/32 output`（`TELA_STRATA_THINK=false` 关闭 thinking，输出 token 不含 reasoning）；译文：`你好，世界！`、`看！一只小海星。`、`跟我一起说！海星！` |

**Run 1（显式 8081 + `state.json` 稳定 key；`TELA_TRANSLATION_LOCAL_ONLY=1`、未设 `ALLOW_ONLINE`）**

| 请求 | 结果 |
| --- | --- |
| `GET /api/v1/providers` | 200、135.4 ms；`strata` 注册，`models/vision_models=["qwen4-35b-a3b-ultra"]`，探测 88.2 ms |
| `POST /api/v1/audio/translate`（en→zh，3 句，显式 `TELA_TRANSLATION_MODEL`） | **200、1.356 s**；`provider=strata`、`placeholder=false`、usage 237/100 |

**Run 2（直接引擎 `127.0.0.1:8083`，`TELA_STRATA_INSTANCE_DIR` 推导 port＋动态 key）**

| 请求 | 结果 |
| --- | --- |
| `GET /api/v1/providers` | 200、158.4 ms；`source=env:TELA_STRATA_INSTANCE_DIR`、`api_key_source=dir:TELA_STRATA_INSTANCE_DIR`、探测 95.7 ms |
| `POST /api/v1/audio/translate`（en→zh，3 句） | **200、1.336 s**；`provider=strata`、`placeholder=false`、usage 237/255（未关 thinking，含 reasoning tokens） |

**基础协议探针（直接对引擎／host，未改任何 Strata 配置）**

| 请求 | 结果 |
| --- | --- |
| `GET 127.0.0.1:8083/v1/models`（实例 `api_key`） | 200、64 ms；`qwen4-35b-a3b-ultra`、`input_modalities=["text","image"]`、context 524288 |
| 同上不带 key | 401 `missing or wrong API key` |
| `POST 127.0.0.1:8083/v1/chat/completions` 中文／英文最小请求 | 200；中文 `content` 返回中文（thinking 通过 `reasoning_content`）；英文 6.17 s 回 `Hello, world.` |
| 同上 `response_format={"type":"json_object"}` | 200、0.58 s；`{"translations":["你好，世界！"]}` |
| `POST 127.0.0.1:8083/v1/messages`（Anthropic 表面） | 200、0.29 s；`type=message`（返回 thinking block；Tela 不使用此表面） |
| `GET 127.0.0.1:8081/v1/models`（`state.json` `serving.apiKey`） | 200、97 ms；`qwen4-35b-a3b-ultra` |
| `POST 127.0.0.1:8081/v1/chat/completions` | 200、4.35 s；`content="Hi there! 👋"` |
| 同上 `response_format=json_object` | 200、0.97 s；`{"translations":["你好，世界！"]}` |
| `GET 127.0.0.1:8080/v1/models` | 200、10 ms；同 8081 |
| `GET http://<gpu-host-ip>:8080/v1/models`（显式 LAN，现场 Mac 直连） | 200、48.5 ms；`qwen4-35b-a3b-ultra` |
| `POST http://<gpu-host-ip>:8080/v1/chat/completions`（显式 LAN，中文） | 200、531 ms；`content="你好，世界。"`（未打印 body／key） |
| `POST http://<gpu-host-ip>:8080/v1/chat/completions` 关闭 thinking（`chat_template_kwargs.enable_thinking=false`） | 200；`reasoning_content` 缺失、`reasoning_tokens=0`、`completion_tokens=2` |
| host / engine 错 key 或空 key | 401 |
| `<local-llm-root>\Strata-LAN\gateway.mjs` | 未运行；`gateway.log` 最后一次为 `listen EADDRINUSE`（8082 被 `vision-share-proxy.mjs` 占用） |

## 4. 遗留 / 后续建议

- `scripts/windows/env.ps1` 已於 PR #107 後續（本分支 `tela-strata-env`）在 `$featureMap` 加入
  `TELA_STRATA_STATE_FILE=C:\Users\user\.strata\data\state.json`、`TELA_STRATA_THINK=false`、
  `TELA_STRATA_TIMEOUT=60`（模型与翻译模型仍动态发现，不写死 `TELA_STRATA_MODELS`／
  `TELA_TRANSLATION_MODEL`）；`TELA_STRATA_BASE_URL` 刻意不预设（代码默认 loopback
  `http://127.0.0.1:8080/v1`，只有显式设 URL 才走 LAN）。`env.ps1` 只读取 `state.json`
  （不写 C:）；`TELA_TRANSLATION_ADAPTER_MODE=strata` 仍未预设，由独立环境决定是否加；
  主機 `<tela-root>\scripts\windows\env.ps1` 尚未同步（屬後續部署事項）。
- `<local-llm-root>\Models\vision-share-proxy.mjs` 仍硬编码 `qwen3.8-flash-next-iq3_s`／`iq3_s`；当前
  引擎载入 `qwen4-35b-a3b-ultra` 时它不可用（发 `iq3_s` 回 404）。未改它；若以后要对外共享
  当前模型，应改为从 `/v1/models` 动态取 id/alias 或由维护者更新。
- `<local-llm-root>\Strata-LAN\gateway.mjs` 若要恢复，需要换端口（8082 被占）、修正 SYSTEM
  homedir 下的 `state.json` 读取，并备份配置；本次不需要也不建议同时启用，避免双入口混淆。
- Anthropic `/v1/messages` 原生 adapter 未做（Tela provider 层目前只有 OpenAI-compatible
  通用 adapter，规划列 P1）；Strata 的 Anthropic 表面已确认可用，未来需要时可复用同一
  鉴权／KeyRef。
- LAN 访问默认关闭（需显式 URL），且 8080 是明文 HTTP；若跨机正式使用，建议在 Strata 前
  加 HTTPS 反向代理并限制防火墙来源。
- 显式设置的私有 LAN endpoint 仍标 `local=True`（与既有 `is_local_endpoint` 语义一致，
  可信内网 `local_only` 放行）；这配合默认 loopback 使用，不要默认指向不可信网段。

## 5. 桌面自啟與模型自動載入（2026-12-23）

重開機後 Strata desktop 不會自啟、`auto-load.enabled=false`，已由兩個持久工作排程補上：
`StrataDesktopAutostart`（登入 +15 s 跑 `scripts/windows/start-strata-desktop.ps1`，已有
`strata-desktop` 行程就跳過、否則啟動 `<local-llm-root>\Strata\strata-desktop.exe`）與
`StrataModelAutoload`（登入 +60 s 跑 `scripts/windows/start-strata.ps1`；等 8081／8080 後，
對已載模型為冪等 no-op，未載才 `POST /api/native/operations` 載入 `qwen4-35b-a3b-ultra`）。
兩者皆為 `gpu-host\user` InteractiveToken／Limited，需互動登入（AutoAdminLogon 開啟）；
`state.json` 的 `%USERPROFILE%` 實際是 `C:\Users\user`。登記腳本
`scripts/windows/register-strata-autostart.ps1`（`-TaskUser` 預設 `gpu-host\user`、可傳 `-Force`）；
詳見 `docs/OPERATIONS-P-WORKBENCH.md` §9.7 與 bot home `evals/strata-autostart-report.md`。
未改 Strata 的 `auto-load` 設定與運行中實例。
