import { useState } from 'react';
import {
  ActionRow,
  Badge,
  InfoNote,
  PageHeader,
  Panel,
  StateBadge,
  StatTile,
  Table,
  Tabs,
  type Column,
} from '../components/ui';
import {
  AUDIO_DEFAULT_POLICY,
  AUDIO_POLICY_META,
  BACKUP_STATUS,
  C_GUARD,
  ENGINE_STATUS,
  ENV_GUARD_ITEMS,
  PATH_SETTINGS,
} from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { AudioPolicy, EnvGuardItem, PathSetting } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api, describeApiError } from '../lib/api';
import { ApiConnectionPanel } from '../components/ApiConnectionPanel';
import {
  LiveBackupsPanel,
  LiveCScanPanel,
  LiveDiskPanel,
  LiveGpuLeasesPanel,
  LiveGpuMetricsPanel,
  LiveOpsRunsPanel,
  LiveOpsStatGrid,
  useLiveOperations,
} from '../components/LiveOperations';
import { DailyReportPanel, WebhookSubscriptionsPanel } from '../components/LiveGovernance';
import { LiveSystemInsightsSection } from '../components/LiveSystemInsights';

type TabId = 'paths' | 'guard' | 'system' | 'webhooks' | 'reports' | 'rules' | 'license';

const LICENSES = [
  { name: 'MiniMax H3 權重', license: 'MiniMax H3 Community License（含地區限制）', note: '工作台需在設定頁顯示授權資訊；擴散前確認合規。', tone: 'warn' as const },
  { name: 'tela 0.5.20（abi v5）', license: 'Apache 2.0', note: '推理引擎；版本鎖定並先跑回歸。', tone: 'ok' as const },
  { name: 'Qwen3-TTS', license: 'Apache 2.0（10 語言，~4 GB VRAM）', note: '配音／克隆本地首選；需角色聲音卡同意。', tone: 'ok' as const },
  { name: 'VoxCPM2', license: 'Apache 2.0（2B，30 語言＋9 方言，~8 GB）', note: '配音／克隆候選。', tone: 'ok' as const },
  { name: 'ACE-Step 1.5', license: 'MIT（<4 GB VRAM）', note: '音樂／音效本地首選；library license_status=local_mit。', tone: 'ok' as const },
  { name: 'faster-whisper／ffmpeg', license: 'MIT／LGPL（依套件）', note: 'Whisper 走 CPU（40 核）；ffmpeg 9.0。', tone: 'ok' as const },
  { name: '線上模型（DashScope／OpenAI-compatible）', license: '供應商條款', note: '需外送白名單、成本預算與資料出境評估。', tone: 'info' as const },
];

export function SettingsPage({ onNavigate }: PageProps) {
  const [tab, setTab] = useState<TabId>('paths');
  const [audioPolicy, setAudioPolicy] = useState<AudioPolicy>(AUDIO_DEFAULT_POLICY);
  const [toggles, setToggles] = useState({ strictGuard: true, autoBackup: true, scanDaily: true });
  const [notice, pushNotice] = useNotice();
  const ops = useLiveOperations(api.mode === 'live');

  const runHealthCheck = async () => {
    if (api.mode !== 'live') {
      pushNotice('健康檢查完成：tela /health 200、Ollama 200、ffmpeg 9.0、CUDA 13.3、sm_120、P: 可讀寫（mock）');
      return;
    }
    try {
      const health = await api.health();
      const host = await api.systemHost();
      pushNotice(`健康檢查成功：GET /health → ${health.status}；host ${host.system}/${host.machine} · Python ${host.python}`);
    } catch (err) {
      const info = describeApiError(err);
      pushNotice(`健康檢查失敗：${info.title} — ${info.message}`);
    }
  };

  const pathColumns: Column<PathSetting>[] = [
    { key: 'key', header: '用途', render: (p) => <span className="mono cell-strong">{p.key}</span> },
    { key: 'path', header: '路徑', render: (p) => <span className="mono">{p.path}</span> },
    { key: 'note', header: '說明', render: (p) => <span>{p.note}</span> },
    { key: 'usage', header: '用量', render: (p) => <span className="mono small">{p.usage}</span> },
    { key: 'state', header: '狀態', render: (p) => <StateBadge state={p.state} /> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (p) =>
        p.key === 'c-drive' ? (
          <span className="muted">不可寫入</span>
        ) : (
          <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已測試路徑權限：${p.path} 可讀寫（mock acl-probe）`)}>
            測試權限
          </button>
        ),
    },
  ];

  const envColumns: Column<EnvGuardItem>[] = [
    { key: 'name', header: '環境變數', render: (e) => <span className="mono cell-strong">{e.name}</span> },
    { key: 'value', header: '注入值', render: (e) => <span className="mono">{e.value}</span> },
    { key: 'purpose', header: '用途', render: (e) => <span>{e.purpose}</span> },
    { key: 'state', header: '狀態', render: () => <Badge tone="ok" dot>已注入</Badge> },
  ];

  return (
    <div className="page">
      <PageHeader
        index={15}
        title="設定"
        priorities={['P0-MVP']}
        subtitle="引擎與 GPU、路徑 <tela-root>、env／C: 零寫入守衛、音訊政策、備份與授權資訊。"
        actions={
          <>
            <button type="button" className="btn" onClick={runHealthCheck}>
              執行健康檢查
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('capability probe 完成：0.5.20 / abi v5 能力表已鎖定（mock；升版先跑回歸）')}>
              能力探測（probe）
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('acl-probe 通過：服務帳號可讀 <tela-root>\\secrets、可寫 temp、可讀 tools（mock，fail-fast）')}>
              執行 acl-probe
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />
      <ApiConnectionPanel />
      {api.mode === 'live' && (
        <InfoNote tone="info">
          Live 模式：磁碟用量（GET /system/disk）、C: 掃描 baseline 摘要（GET /system/c-scan）、備份摘要（GET /system/backups）、GPU 租約（GET/POST/DELETE /gpu/leases）與 GPU 即時指標（GET /system/gpu：利用率／顯存／溫度）改為真實資料，沒有資料時顯示 unknown／尚未執行（不偽造掃描結果或 GPU 讀數）；C: 掃描執行／備份執行（POST /system/c-scan:run、POST /system/backups:run，202＋回執）與 GET /system/ops/runs 回執列表只對本機 admin token 顯示（非 admin 隱藏按鈕並說明）；本頁新增「Webhooks 訂閱」與「每日報表」分頁（Webhook 管理需 admin；日報 GET 可讀、POST 需 admin；GPU 租約申請需 produce／train／admin、釋放僅 owner／admin）。路徑規劃表、C: 守衛開關、音訊政策與審核規則仍是靜態規劃／尚未有寫入端點。API base、token 與連線測試見上方「API 連線與認證」。
        </InfoNote>
      )}

      {api.mode === 'live' ? (
        <LiveOpsStatGrid ops={ops} />
      ) : (
        <div className="stat-grid stat-grid-4">
          <StatTile label="根目錄" value="<tela-root>" hint="剩餘 1.86 TB；唯一開發／執行根目錄，不使用 C:" tone="ok" icon="◈" />
          <StatTile label="C: 零寫入守衛" value={C_GUARD.state === 'ok' ? '正常' : '告警'} hint={`上次掃描 ${C_GUARD.lastScanAt} · 24h 新檔 ${C_GUARD.newFiles24h}`} tone={C_GUARD.state === 'ok' ? 'ok' : 'danger'} icon="⛨" />
          <StatTile label="引擎" value={`tela ${ENGINE_STATUS.version}`} hint={`${ENGINE_STATUS.abi} · 版本鎖定 · ${ENGINE_STATUS.listen}`} tone="p0mvp" icon="▶" />
          <StatTile label="備份" value={BACKUP_STATUS.restoreVerified ? '還原驗證通過' : '待驗證'} hint={`${BACKUP_STATUS.schedule} → ${BACKUP_STATUS.target}`} tone={BACKUP_STATUS.restoreVerified ? 'ok' : 'warn'} icon="⛁" />
        </div>
      )}

      <Tabs
        items={[
          { id: 'paths', label: '路徑與磁碟' },
          { id: 'guard', label: 'env／C: 守衛', count: ENV_GUARD_ITEMS.length },
          { id: 'system', label: '系統狀態與 API' },
          { id: 'webhooks', label: 'Webhooks 訂閱' },
          { id: 'reports', label: '每日報表' },
          { id: 'rules', label: '音訊政策、審核與備份' },
          { id: 'license', label: '授權與安全' },
        ]}
        active={tab}
        onChange={(id) => setTab(id as TabId)}
      />

      {tab === 'paths' && (
        <>
          {api.mode === 'live' && <LiveGpuMetricsPanel ops={ops} />}
          {api.mode === 'live' && <LiveDiskPanel ops={ops} />}
          {api.mode === 'live' && <LiveGpuLeasesPanel ops={ops} />}
          <Panel title="路徑規劃（不使用 C:）" subtitle="專案檔、快取、模型、工具、DB、備份全部落在 <tela-root>（可選 R: 歸檔、B: 備份）。" padded={false}>
            <Table columns={pathColumns} rows={PATH_SETTINGS} rowKey={(p) => p.key} dense />
            <div className="panel-foot-note">
              長路徑與中文空格需測試（subprocess 全用 list args，不拼 shell）；每個 adapter 加中文空格路徑測試；MVP 用服務帳號跑 acl-probe，失敗 fail-fast。
            </div>
          </Panel>
          {api.mode === 'live' ? (
            <LiveBackupsPanel ops={ops} />
          ) : (
          <Panel title="備份狀態" subtitle="每日自動備份資料庫與關鍵 metadata 到 B:（含還原驗證腳本）；素材不自動刪除。">
            <div className="kv-grid">
              <div className="kv">
                <span className="kv-key">上次備份</span>
                <span className="kv-val mono">{BACKUP_STATUS.lastBackupAt}</span>
              </div>
              <div className="kv">
                <span className="kv-key">目標</span>
                <span className="kv-val mono">{BACKUP_STATUS.target}</span>
              </div>
              <div className="kv">
                <span className="kv-key">大小</span>
                <span className="kv-val">{BACKUP_STATUS.size}</span>
              </div>
              <div className="kv">
                <span className="kv-key">排程</span>
                <span className="kv-val">{BACKUP_STATUS.schedule}</span>
              </div>
              <div className="kv">
                <span className="kv-key">還原驗證</span>
                <span className="kv-val">
                  <Badge tone={BACKUP_STATUS.restoreVerified ? 'ok' : 'warn'} dot>
                    {BACKUP_STATUS.restoreVerified ? '通過' : '未驗證'}
                  </Badge>
                </span>
              </div>
            </div>
            <ActionRow>
              <button type="button" className="btn btn-sm" onClick={() => pushNotice('已啟動手動備份到 D:\\<tela-root>備份（mock）')}>
                立即備份
              </button>
              <button type="button" className="btn btn-sm" onClick={() => pushNotice('已執行還原驗證腳本：DB 412 MB 可還原、metadata checksum 一致（mock）')}>
                執行還原驗證
              </button>
            </ActionRow>
          </Panel>
          )}
          {api.mode === 'live' && <LiveOpsRunsPanel ops={ops} />}
        </>
      )}

      {tab === 'guard' && (
        <>
          {api.mode === 'live' ? (
            <>
              <LiveCScanPanel ops={ops} />
              <InfoNote tone="info">
                Live 模式：唯讀 baseline 摘要如上（GET /system/c-scan）。手動掃描按鈕（POST /system/c-scan:run，202＋回執，GET /system/ops/runs/:id 與下方回執面板）僅 admin token 顯示；守衛開關與 Job Object 測試仍無後端寫入端點，以下為靜態規劃參考，不假裝掃描結果。
              </InfoNote>
            </>
          ) : (
          <Panel
            title="C: 零寫入守衛（P0-MVP）"
            subtitle="啟動自檢＋每日掃描 C: 近 24h 新檔（OS pagefile／崩潰傾印除外）；Job Object 子行程樹。"
            actions={<Badge tone={C_GUARD.state === 'ok' ? 'ok' : 'danger'} dot>狀態：{C_GUARD.state === 'ok' ? '正常' : '告警'}</Badge>}
          >
            <div className="guard-grid">
              <div className="guard-card">
                <div className="guard-title">
                  <Badge tone="ok" dot>24h 掃描：{C_GUARD.newFiles24h} 個新檔</Badge>
                </div>
                <div className="cell-sub">上次掃描：{C_GUARD.lastScanAt}</div>
                <div className="cell-sub">掃描目錄：{C_GUARD.scannedDirs.join('、')}</div>
                <div className="cell-sub">排除：{C_GUARD.excluded}</div>
              </div>
              <div className="guard-card">
                <div className="guard-title">
                  <Badge tone="ok" dot>{C_GUARD.jobObject}</Badge>
                </div>
                <div className="cell-sub">Windows 以 Job Object 綁定 tela／trainer／TTS 子行程；服務停止或取消時整樹終止，避免孤兒佔 VRAM。</div>
              </div>
              <div className="guard-card">
                <div className="guard-title">
                  <Badge tone="info" dot>審計與告警</Badge>
                </div>
                <div className="cell-sub">gpu_lease、approval_request、voice.consent_revoked 都有 audit；agent token 每日寫入上限；C: 告警會出現在總覽。</div>
              </div>
            </div>
            <ActionRow>
              <button type="button" className="btn btn-primary" onClick={() => pushNotice('已重新掃描 C: 近 24h 新檔：0 個（pagefile／崩潰傾印不計；mock）')}>
                重新掃描 C:
              </button>
              <button type="button" className="btn" onClick={() => pushNotice('已測試 Job Object 子行程樹終止：3 個子行程樹成功終止、VRAM 已釋放（mock）')}>
                測試 Job Object 終止
              </button>
              <button
                type="button"
                className={`btn ${toggles.strictGuard ? 'btn-primary' : ''}`}
                onClick={() => {
                  setToggles((t) => ({ ...t, strictGuard: !t.strictGuard }));
                  pushNotice(`嚴格 C: 守衛 → ${!toggles.strictGuard ? '開啟' : '關閉'}（mock；建議保持開啟）`);
                }}
              >
                嚴格守衛：{toggles.strictGuard ? '開' : '關'}
              </button>
            </ActionRow>
          </Panel>
          )}

          <Panel
            title="子行程環境變數注入"
            subtitle="啟動時統一注入；USERPROFILE／LOCALAPPDATA 是否重導由 M0 驗證安全。"
            padded={false}
          >
            <Table columns={envColumns} rows={ENV_GUARD_ITEMS} rowKey={(e) => e.name} dense />
          </Panel>
        </>
      )}

      {tab === 'system' && (
        <>
          {api.mode === 'live' ? (
            <LiveSystemInsightsSection />
          ) : (
            <InfoNote tone="info">
              系統狀態總覽（GET /system/status）、GPU 指標歷史（GET /system/gpu/history）、C: 掃描歷史與告警（GET /system/c-scan/history）與 OpenAPI 摘要（GET /system/openapi-summary）僅在 live 模式顯示真實資料；mock 模式不偽造。
            </InfoNote>
          )}
        </>
      )}

      {tab === 'webhooks' && (
        <WebhookSubscriptionsPanel isAdmin={api.mode === 'live' ? ops.isAdmin : true} />
      )}

      {tab === 'reports' && (
        <DailyReportPanel isAdmin={api.mode === 'live' ? ops.isAdmin : true} />
      )}

      {tab === 'rules' && (
        <div className="grid-2 grid-aside">
          <Panel title="音訊政策預設（系列可覆寫）" subtitle="新系列預設沿用此 audio_policy；已建立系列可在「系列」頁單獨設定。">
            <div className="policy-grid">
              {(Object.keys(AUDIO_POLICY_META) as AudioPolicy[]).map((p) => {
                const meta = AUDIO_POLICY_META[p];
                const active = audioPolicy === p;
                return (
                  <button
                    type="button"
                    key={p}
                    className={`policy-card ${active ? 'is-active' : ''}`}
                    onClick={() => setAudioPolicy(p)}
                    aria-pressed={active}
                  >
                    <div className="policy-head">
                      <span className="radio" aria-hidden="true">{active ? '●' : '○'}</span>
                      <span className="mono policy-name">{meta.label}</span>
                      <Badge tone={p === 'native' ? 'ok' : p === 'external_dub' ? 'info' : 'warn'}>{meta.badge}</Badge>
                    </div>
                    <div className="policy-desc">{meta.description}</div>
                    <div className="policy-detail">{meta.detail}</div>
                  </button>
                );
              })}
            </div>
            <ActionRow>
              <button type="button" className="btn btn-primary" onClick={() => pushNotice(`已儲存預設音訊政策 = ${audioPolicy}（mock；不影響既有系列已凍結的 tracks）`)}>
                儲存預設音訊政策
              </button>
              <button type="button" className="btn" onClick={() => pushNotice('已重設為出廠預設 native（mock）')}>
                重設預設
              </button>
            </ActionRow>
            <InfoNote tone="info">
              預設參數：解析度 1376×768、294 幀 @ 24fps（12.25s）、重做最多 2 次、失敗重試 3 次後 parked、抽查比例 10%（影子初期 100%）、loudnorm -16 LUFS、true peak ≤ -1.0 dBTP。
            </InfoNote>
          </Panel>

          <div className="stack">
            <Panel title="審核規則（可依系列設定）" subtitle="Q0–Q3＋Q1a；錯誤帶回模型重試最多 2 次。">
              <ul className="plain-list">
                <li><Badge tone="p0mvp">Q0</Badge> 提示詞閘門（擋渲染）：來源憑證、結構校驗 0 錯誤、時間軸到 12.25s；external_dub 檢查聲音卡同意。</li>
                <li><Badge tone="info">Q1／Q1a</Badge> 自動技術檢查（不擋）：解析度、294 幀、12.25s、音軌存在、無黑幀／凍幀、音量；Q1a LUFS／true peak／靜音／爆音／時長。</li>
                <li><Badge tone="shadow">Q2</Badge> 內容審核（VLM 影子＋人）：角色數量與外觀、首幀描述、無文字／縫線、無融化多肢、劇情動作；音訊 4 項。</li>
                <li><Badge tone="warn">Q3</Badge> 成片審核（只擋交付）：字幕對齊、台詞核對、無跳音、節奏、配樂／片頭尾。</li>
              </ul>
              <ActionRow>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice('已開啟 Q2 審核清單編輯（mock：沿用 Ollie QA checklist，可依系列調整）')}>
                  編輯 Q2 清單
                </button>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice('已開啟原因標籤管理（mock：角色外觀不符、多出角色、畫面文字、動作未發生、風格突變、配樂蓋過對白、台詞缺漏、字幕不同步…）')}>
                  編輯原因標籤
                </button>
              </ActionRow>
            </Panel>

            <Panel title="備份與保留" subtitle="每日自動備份資料庫與關鍵 metadata 到 B:（含還原驗證腳本）。">
              <div className="kv-grid kv-single">
                <div className="kv">
                  <span className="kv-key">自動備份</span>
                  <span className="kv-val">
                    <button
                      type="button"
                      className={`toggle ${toggles.autoBackup ? 'is-on' : ''}`}
                      onClick={() => setToggles((t) => ({ ...t, autoBackup: !t.autoBackup }))}
                      aria-pressed={toggles.autoBackup}
                    >
                      <span className="toggle-knob" />
                      {toggles.autoBackup ? '開' : '關'}
                    </button>
                  </span>
                </div>
                <div className="kv">
                  <span className="kv-key">每日 C: 掃描</span>
                  <span className="kv-val">
                    <button
                      type="button"
                      className={`toggle ${toggles.scanDaily ? 'is-on' : ''}`}
                      onClick={() => setToggles((t) => ({ ...t, scanDaily: !t.scanDaily }))}
                      aria-pressed={toggles.scanDaily}
                    >
                      <span className="toggle-knob" />
                      {toggles.scanDaily ? '開' : '關'}
                    </button>
                  </span>
                </div>
                <div className="kv">
                  <span className="kv-key">event 表保留</span>
                  <span className="kv-val">30 天或最近 N 筆（避免無限增長）；log rotation 啟用。</span>
                </div>
                <div className="kv">
                  <span className="kv-key">素材刪除</span>
                  <span className="kv-val">素材不自動刪除；刪除與覆蓋只開放 admin 並寫 audit。</span>
                </div>
              </div>
              <ActionRow>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice('已開啟備份還原演練（mock；還原到 <tela-root>\\temp\\restore-test 驗證）')}>
                  還原演練
                </button>
                <button type="button" className="btn btn-sm" onClick={() => onNavigate('agent-api')}>
                  查看 audit/events →
                </button>
              </ActionRow>
            </Panel>
          </div>
        </div>
      )}

      {tab === 'license' && (
        <>
          <Panel title="授權資訊" subtitle="遵守 MiniMax H3 Community License（含地區限制）；工作台在設定頁顯示授權資訊。">
            <div className="license-grid">
              {LICENSES.map((l) => (
                <div className="license-card" key={l.name}>
                  <div className="license-head">
                    <span className="cell-strong">{l.name}</span>
                    <Badge tone={l.tone}>{l.license}</Badge>
                  </div>
                  <div className="cell-sub">{l.note}</div>
                </div>
              ))}
            </div>
          </Panel>
          <div className="grid-2">
            <Panel title="安全設定" subtitle="MVP 只綁 127.0.0.1＋Agent A 同機；區網開放列上線版（必須 API 金鑰＋反向代理 TLS）。">
              <ul className="plain-list">
                <li>API base URL：<span className="mono">http://127.0.0.1:8000/api/v1</span>（MVP 僅本機；core config 預設 port 8000，TELA_PORT 可覆寫；dev 建議走 Vite proxy /api → 8000）。</li>
                <li>請求頭 <span className="mono">Authorization: Bearer &lt;key&gt;</span>；token 分 scope（read／produce／review／models／train／voice／admin）並可限系列。</li>
                <li>admin token 只允許 REST／本機、不暴露在 MCP；審核 token 不能改寫生成參數。</li>
                <li>線上模型 API key 存 <span className="mono"><tela-root>\secrets\</span>（ACL 限制）或環境變數，不入庫、不進 log、不放 C:。</li>
                <li>大模型交來的提示詞／劇本只當資料處理（防 prompt injection）；寫檔路徑限制在專案目錄與暫存區。</li>
                <li>所有寫入需 idempotency、expected_version／lease；狀態與事件同一交易；所有寫入 audit 並記 agent 身分。</li>
              </ul>
              <ActionRow>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice('已開啟 API 金鑰角色設定（mock；金鑰遮罩顯示，不可寫入 DB／log）')}>
                  API 金鑰角色
                </button>
                <button type="button" className="btn btn-sm" onClick={() => onNavigate('agent-api')}>
                  前往 Agent 與 API →
                </button>
              </ActionRow>
            </Panel>
            <Panel title="部署與服務" subtitle="Windows 11 Pro for Workstations（127.0.0.1 / gpu-host）· RTX 6000D 83.6 GiB · 248 GiB RAM。">
              <div className="kv-grid kv-single">
                <div className="kv">
                  <span className="kv-key">服務執行</span>
                  <span className="kv-val">NSSM／WinSW 包成 Windows Service（或工作排程開機啟動）；驗證未登入也能產片。</span>
                </div>
                <div className="kv">
                  <span className="kv-key">帳號／ACL</span>
                  <span className="kv-val">SSH：gpu-host\user；服務帳號對 tools／models 唯讀執行、對 <tela-root> 可讀寫；acl-probe fail-fast。</span>
                </div>
                <div className="kv">
                  <span className="kv-key">SQLite</span>
                  <span className="kv-val">WAL、單一寫入者、busy_timeout；重啟後從斷點續跑；event 表保留策略。</span>
                </div>
                <div className="kv">
                  <span className="kv-key">引擎備援</span>
                  <span className="kv-val">連續 3 次失敗由人確認切到 ComfyUI 備援並發 engine.down（不自動悄悄切換）；多卡各一實例列 P1。</span>
                </div>
                <div className="kv">
                  <span className="kv-key">前端</span>
                  <span className="kv-val">React + Vite（由後端直接提供 dist/）；目前為 mock 模式，切成 live 即打 /api/v1。</span>
                </div>
              </div>
            </Panel>
          </div>
        </>
      )}
    </div>
  );
}
