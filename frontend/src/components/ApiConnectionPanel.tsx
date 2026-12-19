import { useState } from 'react';
import { api, clearApiToken, describeApiError, setApiToken } from '../lib/api';
import { useAction, useApiTokenSummary } from '../lib/useLive';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { ActionRow, Badge, InfoNote, Panel } from './ui';

/**
 * API 連線與 token 設定（設定頁與 Agent 與 API 頁共用）。
 * Token 只存 localStorage，介面僅顯示遮罩；永不寫 console／log 或完整顯示。
 */
export function ApiConnectionPanel() {
  const summary = useApiTokenSummary();
  const [tokenInput, setTokenInput] = useState('');
  const [testResult, setTestResult] = useState<{ health: string; host: string } | null>(null);
  const [notice, pushNotice] = useNotice();
  const action = useAction();

  const saveToken = () => {
    const value = tokenInput.trim();
    if (!value) {
      pushNotice('請先輸入 token');
      return;
    }
    setApiToken(value);
    setTokenInput('');
    pushNotice('已儲存 token 到瀏覽器 localStorage（介面只顯示遮罩；不寫入 log／console）');
  };

  const clearToken = () => {
    clearApiToken();
    setTestResult(null);
    pushNotice(
      summary.envConfigured
        ? '已清除 localStorage token；仍會使用環境變數 token'
        : '已清除 token（localStorage）',
    );
  };

  const testConnection = async () => {
    setTestResult(null);
    const result = await action.run(async () => {
      const health = await api.health();
      const host = await api.systemHost();
      return { health, host };
    });
    if (result) {
      setTestResult({
        health: result.health.status,
        host: `${result.host.system} / ${result.host.machine} / Python ${result.host.python}`,
      });
      pushNotice(
        api.mode === 'live'
          ? '連線測試成功：GET /health + GET /system/host'
          : 'mock 模式：MockTelaApi.health() 測試成功（未發網路請求）',
      );
    }
  };

  const errInfo = action.error ? describeApiError(action.error) : null;

  return (
    <>
      <NoticeBar notice={notice} />
      <Panel
        title="API 連線與認證"
        subtitle="Live 模式打後端 /api/v1；token 只存在瀏覽器 localStorage（key: tela-api-token），或開發時用 VITE_TELA_TOKEN。"
        actions={
          <div className="inline-tags">
            <Badge tone={api.mode === 'live' ? 'online' : 'warn'} dot>
              {api.mode === 'live' ? 'Live API' : 'Mock 模式'}
            </Badge>
            <Badge tone={summary.hasToken ? 'ok' : 'muted'}>
              token：{summary.hasToken ? summary.masked : '未設定'}
            </Badge>
          </div>
        }
      >
        <div className="kv-grid">
          <div className="kv">
            <span className="kv-key">目前模式</span>
            <span className="kv-val mono">{api.mode}</span>
          </div>
          <div className="kv">
            <span className="kv-key">API base URL</span>
            <span className="kv-val mono">{api.baseUrl}</span>
          </div>
          <div className="kv">
            <span className="kv-key">token 來源</span>
            <span className="kv-val">
              {summary.source === 'localStorage'
                ? 'localStorage（設定頁／Agent 與 API 頁輸入）'
                : summary.source === 'env'
                  ? '環境變數（VITE_TELA_TOKEN／VITE_API_TOKEN）'
                  : '未設定（live 模式請求會回 401）'}
            </span>
          </div>
          <div className="kv">
            <span className="kv-key">token 遮罩</span>
            <span className="kv-val mono">{summary.masked}</span>
          </div>
        </div>

        <div className="live-token-row">
          <input
            className="input"
            type="password"
            value={tokenInput}
            onChange={(event) => setTokenInput(event.target.value)}
            placeholder="貼上 admin 或 agent token（只存 localStorage，不會顯示完整內容）"
            autoComplete="off"
            spellCheck={false}
            aria-label="API token 輸入"
          />
          <ActionRow>
            <button type="button" className="btn btn-primary" onClick={saveToken} disabled={!tokenInput.trim()}>
              儲存 token
            </button>
            <button type="button" className="btn" onClick={clearToken} disabled={!summary.stored}>
              清除 token
            </button>
            <button type="button" className="btn" onClick={testConnection} disabled={action.pending}>
              {action.pending ? '測試中…' : '測試連線（/health + /system/host）'}
            </button>
          </ActionRow>
        </div>

        {testResult && (
          <InfoNote tone="ok">
            連線成功：health=<span className="mono">{testResult.health}</span>；host=
            <span className="mono">{testResult.host}</span>
          </InfoNote>
        )}
        {errInfo && (
          <InfoNote tone="danger">
            <strong>{errInfo.title}</strong>：{errInfo.message}
            <div className="cell-sub">{errInfo.hint}</div>
          </InfoNote>
        )}
        {api.mode === 'live' && !summary.hasToken && (
          <InfoNote tone="warn">
            尚未設定 token：除了 GET /health 之外，大部分 /api/v1 端點都需要
            <span className="mono"> Authorization: Bearer &lt;token&gt;</span>，未帶會回 401。
          </InfoNote>
        )}
        <InfoNote tone="info">
          安全提醒：token 只存此瀏覽器 localStorage，不寫入 console／log、不進 repo、不顯示完整值；截圖或共用電腦使用完請清除。
          {api.mode === 'live' && (
            <>
              {' '}建議走同源 Vite dev proxy 的 <span className="mono">/api/v1</span>（<span className="mono">vite.config.ts</span>
              已 proxy <span className="mono">/api</span> → 後端預設 <span className="mono">http://127.0.0.1:8000</span>，
              可用 <span className="mono">TELA_PORT</span>／<span className="mono">VITE_BACKEND_TARGET</span> 覆寫）。
            </>
          )}
        </InfoNote>
        {api.mode === 'live' && (
          <InfoNote tone="warn">
            CORS 提示：後端已載入 CORSMiddleware，預設只允許 <span className="mono">http://localhost:5173</span> 與
            <span className="mono"> http://127.0.0.1:5173</span>；其他來源（例如區網 IP 或不同 port）請在啟動後端前設定
            <span className="mono"> TELA_CORS_ORIGINS</span>（逗號分隔完整 origin；不允許 <span className="mono">*</span>／
            <span className="mono">null</span>）。若把 <span className="mono">VITE_API_BASE_URL</span> 設成跨來源 URL，
            瀏覽器會封鎖請求與 SSE（Allow-Headers 僅 Authorization／Content-Type／Idempotency-Key）。
            另注意後端 CORS 只 expose <span className="mono">X-Request-ID</span>；跨來源時
            <span className="mono"> X-Total-Count</span>／<span className="mono">X-Next-Offset</span> 分頁 header 讀不到（同源 proxy 不受影響）。
          </InfoNote>
        )}
      </Panel>
    </>
  );
}
