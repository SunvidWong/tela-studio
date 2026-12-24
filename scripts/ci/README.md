# scripts/ci

CI 的正式定義在 `.github/workflows/ci.yml`；本目錄放本機等效指令與輔助腳本。
所有測試皆為 mock／fake，不需要 GPU、tela、ffmpeg、Ollama 或任何外部 API／secrets。

## Workflow jobs

| Job | Runner | 內容 |
| --- | --- | --- |
| `backend` | ubuntu-latest（Python 3.12） | `cd backend`、`python -m pip install -e ".[mcp,test]"`＋`python -m pip install -e ../sdk`、`python -m ruff check . ../sdk ../scripts/adapters ../scripts/resolve ../scripts/secret_scan.py`（gating lint）、`python -m compileall -q app tests ../sdk ../scripts/adapters ../scripts/resolve ../scripts/secret_scan.py`、`python -m tela_studio --version`＋`tela-studio --version` smoke、`python -m pytest -q` |
| `secret-scan` | ubuntu-latest（Python 3.12） | `python scripts/secret_scan.py --scope tracked --no-local-env --root .`（掃 git 追蹤檔的硬編碼憑證／敏感檔名，見 `docs/SECRET_SCAN.md`） |
| `frontend` | ubuntu-latest（Node 22） | `cd frontend`、`npm ci`、`npm run build`（先 `tsc --noEmit` 再 `vite build`） |
| `detect-windows-scripts` | ubuntu-latest | 檢查 `scripts/windows` 是否已有追蹤的 `*.ps1`／`*.psm1`，輸出 `has_scripts` |
| `windows-scripts` | windows-latest（條件執行） | 以 `[System.Management.Automation.Language.Parser]::ParseFile` 解析 `scripts/windows` 的 PowerShell 語法，並用 `scripts/ci/validate_yaml.py` 檢查 YAML；僅當 `detect-windows-scripts` 找到 PowerShell 檔才跑 |

觸發：`pull_request`（所有 PR）與 `push`（`main`、`SunvidWong/**`、`feature/**`、`w*`）。
權限僅 `contents: read`，不使用任何 secrets；同名 workflow／ref 以 concurrency 取消重複的 PR runs。

## 本機重現

```bash
# Backend（建立 .venv，安裝 backend 含 mcp、test extras，ruff check，compileall，pytest；SDK 經 pythonpath import，不安裝）
scripts/ci/run_backend_tests.sh

# Frontend（npm ci + npm run build；cache 預設放 /tmp/tela-npm-cache）
scripts/ci/run_frontend_build.sh

# YAML 語法檢查（檢查 .github/workflows 與 scripts/windows 下的 YAML）
.venv/bin/python scripts/ci/validate_yaml.py
```

與 CI 完全相同的 backend 指令：

```bash
cd backend
python -m pip install -e ".[mcp,test]"
python -m pip install -e ../sdk          # CI 用；本機腳本預設略過以支援離線
python -m ruff check . ../sdk ../scripts/adapters ../scripts/resolve
python -m compileall -q app tests ../sdk ../scripts/adapters ../scripts/resolve
python -m pytest -q
```

`run_backend_tests.sh` 可用環境變數覆寫：`VENV_DIR`（預設 repo 根目錄 `.venv`）、`PYTHON_BIN`（預設找 `python3.12`，其次 `uv venv --python 3.12 --seed`，最後 `python3`）、`TELA_SDK_INSTALL=1`（額外 `pip install -e ../sdk` 以跑 console-script；預設 0，離線可跑）。

## 已知限制

- Ruff 為 gating 品質閘門：版本固定於 `backend/pyproject.toml` 的 `test` extra（`ruff==0.17.8`），設定在 `[tool.ruff]`／`[tool.ruff.lint]`：`target-version="py312"`、`line-length=120`、`select=["E","F","I","UP","B","RUF","C4"]`；`ignore=["E501","B008","RUF001","RUF002","RUF003","UP042"]`（不強制格式化以免大量 churn、FastAPI `Depends`/`Query` 慣用寫法、中文字串全形標點、保留 `str+Enum` 序列化語意）；`tests/**` 放寬 `F811`（pytest fixture 被測試參數同名遮蔽）與 `B017`（MCP SDK 驗證錯誤以 `pytest.raises(Exception)` 斷言）。`cd backend && ruff check .` 應維持 0 issues。
- 尚未導入 `ruff format`；`line-length=120` 僅供新程式參考，`E501` 目前 ignore，日後若要全量格式化建議單獨開 PR。
- `scripts/windows/**` 已隨 M0 腳本整合進 `SunvidWong/w2-integration`，因此此分支的 PR 上 `detect-windows-scripts` 會回報 `has_scripts=true` 並實際執行 `windows-scripts`（PowerShell 語法＋YAML）；若分支未含 `scripts/windows` 則自動跳過該 job。
- YAML 檢查用 PyYAML `safe_load`；PyYAML 為 YAML 1.1，workflow 的裸 `on:` 鍵會被解析成布林 `True`，這是預期行為（GitHub 以 YAML 1.2 解析為字串 `on`）。
- 目前不上傳 build artifact、不產生 coverage 報告，也不跑 Windows backend／frontend 測試（僅 Linux jobs）。
