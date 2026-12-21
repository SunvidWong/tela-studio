# Tela Studio Python SDK + CLI

`tela_studio` 是 Tela Studio REST API（`/api/v1` 常用子集）的純標準庫 Python
客戶端與薄封裝 CLI。不依賴 `requests`／`httpx`，不直接碰資料庫。

```bash
pip install -e sdk
export TELA_STUDIO_URL=http://127.0.0.1:8000/api/v1
export TELA_STUDIO_TOKEN=<api-key>
tela-studio status
tela-studio episodes list <series_id>
```

完整說明（方法／端點對照、錯誤與重試策略、CLI 子命令、測試）見
[`../docs/SDK_AND_CLI.md`](../docs/SDK_AND_CLI.md)。

