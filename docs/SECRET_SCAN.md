# 憑據掃描（Secret Scan）

`scripts/secret_scan.py` 是純標準庫（Python 3.12+、零依賴、零網路）的憑據／敏感檔名掃描器，用來在提交前與 CI 檢查 repo 是否含硬編碼 key/token/private key、`.env` 類檔案或本機 `.env` 值洩漏。設計參考 AI-Short-Drama-Studio 的 `scripts/assert-source-clean.mjs`（MIT，只借掃描規則與白名單思路，程式為自行實作的 Python 版）。

- 腳本：`scripts/secret_scan.py`
- 白名單：`scripts/secret_scan_allowlist.json`
- 測試：`backend/tests/test_secret_scan.py`（7 tests，全部以暫存目錄／合成字串測試）
- CI：`.github/workflows/ci.yml` 的 `secret-scan` job（`python scripts/secret_scan.py --scope tracked --no-local-env --root .`）；`backend` job 的 ruff／compileall 也包含 `../scripts/secret_scan.py`。

## 1. 指令

```bash
# 預設：掃 git 追蹤檔案（git ls-files），並比對本機 .env 值
python scripts/secret_scan.py

# 只掃工作區（含未追蹤檔；排除 .git／node_modules／.venv／dist／playwright-report…）
python scripts/secret_scan.py --scope workspace

# 兩者都掃、輸出 JSON（適合 CI / 工具接入）
python scripts/secret_scan.py --scope all --json

# 指定 root／白名單；--no-local-env 不做本機 .env 值比對（CI 用）
python scripts/secret_scan.py --root . --allowlist scripts/secret_scan_allowlist.json --no-local-env

# 略過白名單（除錯用；CI 不使用）
python scripts/secret_scan.py --no-allowlist --scope workspace
```

| 參數 | 預設 | 說明 |
| --- | --- | --- |
| `--root` | 腳本所在的 repo 根目錄 | 掃描根目錄 |
| `--scope` | `tracked` | `tracked`（`git ls-files`；git 不可用時 fallback workspace 並在 `source=workspace_fallback` 標示）／`workspace`／`all` |
| `--allowlist` | `<root>/scripts/secret_scan_allowlist.json`（存在時） | 白名單 JSON |
| `--no-allowlist` | off | 忽略白名單檔 |
| `--max-file-bytes` | `2000000` | 大於此大小的檔案略過（binary 檔略過） |
| `--no-local-env` | off | 不讀 root／frontend 的 `.env`、`.env.local`、`.env.production(.local)` 值來比對追蹤檔 |
| `--json` | off | 輸出 JSON（`schema: tela.secret_scan/1`） |
| `--quiet` | off | 通過時不輸出摘要 |

Exit code：`0` 無發現；`1` 有發現；`2` 參數／白名單／root 錯誤。輸出只含 `path:line [rule] 說明`，**不輸出實際憑據值**。

## 2. 規則（`rules`）

| rule | 偵測 |
| --- | --- |
| `openai_key` | `sk-` 開頭 16+ 字元的 OpenAI-style key |
| `github_token` | `gh[pousr]_...`／`github_pat_...` |
| `aws_access_key` | `AKIA...`／`ASIA...` 16 碼大寫英數 |
| `google_api_key` | `AIza` 開頭 30+ 字元 |
| `slack_token` | `xox[baprs]-...` |
| `jwt` | 三段 `eyJ...` Base64URL JWT |
| `private_key` | `-----BEGIN [RSA/EC/DSA/OPENSSH/PGP ]PRIVATE KEY[ BLOCK]-----` |
| `url_credentials` | `https://<user>:<password>@host/...` |
| `query_credential` | `?api_key=`／`?token=`／`?access_key=`／`?secret=` 後接 12+ 字元 |
| `literal_credential` | `api_key = "..."`、`password: "..."`、`client_secret=...` 等 8+ 字元字面賦值（排除佔位符與程式表達式） |
| `sensitive_file` | 被追蹤／掃到的 `.env`、`.env.*`（不含 `.env.example`／`.env.sample`／`.env.template`／`.env.dist`）、`*.pem`、`*.key`、`*.p12`、`*.pfx`、`*.jks`、`*.keystore`、`id_rsa`／`id_ed25519` 等敏感檔名 |
| `local_env_value_leak` | 本機 `.env*` 內 `*KEY*`／`*TOKEN*`／`*SECRET*`／`*PASSWORD*`／`*ACCESS*` 的值（長度 ≥8、非佔位）出現在任何掃到的檔案中 |

**不誤報的排除**：
- 佔位符／範例：`your-`、`example`、`placeholder`、`dummy`、`mock`、`fake`、`test`、`change-me`、`xxx`、`<...>`、`{{...}}`、`${...}`、`redacted`、`replace-me`、`not-a-real` 等。
- 程式表達式：`os.getenv(...)`、`settings`／`config`／`env`／`input`／`process` 開頭、`${...}` 模板、全大寫環境常數名（必須含底線，例如 `TELA_API_KEY`；避免把 `AKIA...` 之類純大寫英數 key 當成變數名）。
- 文件中的 markdown 列點 `-`／`*`／`#` 且值含 `<...>`／`...`。
- binary 檔、lockfile（`package-lock.json` 等）、`*.min.js`／`*.map`、大於上限的檔案、符號連結。
- 掃描 `.env` 檔本身時不再重複報 `local_env_value_leak`（仍會報 `sensitive_file`）。

## 3. 白名單

### 3.1 JSON 檔（`scripts/secret_scan_allowlist.json`）

```json
{
  "schema": "tela.secret_scan.allowlist/1",
  "entries": [
    {
      "path": "backend/tests/**",
      "rule": "openai_key",
      "value_pattern": "^sk-(?:[A-Za-z0-9_-]*secret[A-Za-z0-9_-]*|abcdefghijklmnopqrst)$",
      "reason": "backend tests assert credential redaction using synthetic sk-... values containing 'secret'"
    },
    {
      "path": "backend/tests/**",
      "rule": "url_credentials",
      "value_pattern": "^https?://user:pass@127\\.0\\.0\\.1(?::\\d+)?(?:/.*)?$",
      "reason": "tests assert credentials embedded in loopback URLs are rejected"
    }
  ]
}
```

- `path`：以 `fnmatch` 比對 repo 相對路徑（`*` 可跨 `/`，例如 `backend/tests/**`、`src/*.ts`）。
- `rule`：規則 id 或 `*`。
- 可選 `line_pattern`（對整行 regex）與 `value_pattern`（對命中值 regex）收窄範圍；**PR #121 複核後已全部收窄**（見下）。
- `reason` 為必填說明；新增白名單請只放**合成測試資料**，不要放寬到產品碼目錄。

目前白名單 4 條都限定 `backend/tests/**` 並帶 `value_pattern`／`line_pattern`（實際檔案見 `scripts/secret_scan_allowlist.json`）：
- `openai_key`：只接受 `sk-` 內含 `secret` 的合成值或一個固定的 21 字元字母序列 assertion fixture；其它看起來真實的隨機 key（回歸測試以合成 `sk-proj-...` 字串驗證）仍會被報。
- `private_key`：只接受 `assert find_secret_fields(` 行上的單行 RSA private-key header fixture（value regex 以 `(?:RSA )?` 書寫，避免白名單檔自身命中）。
- `url_credentials`：只接受 `user:pass@127.0.0.1` 的 loopback 拒收測試 URL。
- `literal_credential`：只接受 `a = adapter(h, api_key=...)` 行的固定 `sk-secret-key-123`。

### 3.2 行內忽略

在該行或**前一行**加註解即可忽略該行：

```python
TOKEN = "..."  # secret-scan: ignore
# pragma: allowlist secret
// gitleaks: allow
```

（支援 `secret-scan: ignore`／`secret-scan: allow`、`pragma: allowlist secret`、`gitleaks: allow`；只影響該行，不影響整個檔案。）

## 4. CI 與本機

- `.github/workflows/ci.yml` 新增獨立 job `secret-scan`（ubuntu-latest、Python 3.12、無 pip 安裝）：checkout 後執行 `python scripts/secret_scan.py --scope tracked --no-local-env --root .`。
- `backend` job 的 ruff／compileall 指令已加入 `../scripts/secret_scan.py`（保持 ruff 0 issues）。
- `scripts/ci/run_backend_tests.sh` 同步加入 ruff／compileall 與秘密掃描；`scripts/ci/README.md` 已列新 job。
- 提交前建議：

```bash
python scripts/secret_scan.py --scope workspace
cd backend && python -m pytest -q tests/test_secret_scan.py
```

## 5. 測試（`backend/tests/test_secret_scan.py`）

- 合成 key／GitHub token／AWS key／JWT／private key／URL 憑據／query 憑據／字面賦值全部命中且輸出不含原值。
- 佔位符、`os.getenv`、`${...}`、markdown 範例不誤報。
- `.env`／`.pem`／`.env.example`、local env value leak、行內 ignore、JSON allowlist（含 `value_pattern`）行為。
- git tracked vs workspace scope（untracked 檔只在 workspace 命中）。
- CLI `--json`、exit code 0／1／2、非法 allowlist、缺 root。
- 對本 repo tracked 檔實跑須為 0 findings（防白名單與新檔案回歸）。

## 6. 限制

- 只掃目前檔案內容，不掃 git 歷史；若 key 曾進入提交歷史，請立即撤銷／輪換，再用 `git filter-repo`／BFG 清理並以 gitleaks／TruffleHog 等工具掃歷史。
- 正則為高訊號啟發式，可能漏掉非標準格式或短 token；不能取代 secret manager／最小權限與 code review。
- 白名單檔案本身受 code review；`value_pattern` 過寬會降低靈敏度，新增時請盡量收窄。
- `--scope workspace` 會掃未追蹤檔（依 `.gitignore` 以外的目錄排除清單），大型 repo 可能多花幾秒；預設 `tracked` 較快（CI 用）。
