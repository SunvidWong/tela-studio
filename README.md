# Tela Studio

**Tela Studio — Local AI Video Production Workbench**（本地 AI 影片生產工作台）

## 用途

Tela Studio 是一個以本機運算為核心的 AI 影片生產工作台：所有程式、依賴、模型、快取、暫存、日誌與資料庫都放在本機工作磁碟（`<tela-root>`），不依賴雲端服務。

## 目前狀態

**規劃階段（Planning）**：目前倉庫僅包含開發計劃書與系統拓撲圖，尚未開始實作。

## 文件

| 文件 | 說明 |
| --- | --- |
| [docs/tela-h3-development-plan.md](docs/tela-h3-development-plan.md) | Tela H3 本地影片生產工作台 開發計劃書（原檔名：`Tela H3 本地影片生產工作台 開發計劃書.md`） |
| [docs/tela-studio-topology-v47-18c5298a.html](docs/tela-studio-topology-v47-18c5298a.html) | Tela Studio 系統拓撲圖 v47（以瀏覽器開啟） |

## 注意事項

- 本倉庫為 **private（私有）**，僅供授權人員存取；請勿將內容公開或轉為 public。
- **不得提交任何密鑰或敏感資料**：token、PAT、SSH key、deploy key、密碼、憑證、`.env` 或設定檔中的密文。
- **不得提交大型素材或模型**：AI 模型權重、影片素材、匯出成品、快取與資料庫檔案，一律留在本機工作磁碟。
- 開發時的工作目錄為 `<tela-root>`，請勿在系統磁碟 `C:` 建立專案檔案。
