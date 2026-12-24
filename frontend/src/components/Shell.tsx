import { useEffect, useState, type ReactNode } from 'react';
import { api } from '../lib/api';
import { useApiTokenSummary } from '../lib/useLive';
import { getSelectedEpisodeId, getSelectedSeriesId } from '../lib/selection';
import { APP_VERSION, C_GUARD, ENGINE_STATUS, GPU_LIST, SERIES_LIST, SESSION_CONTEXT } from '../lib/mock';
import { NAV_GROUPS, NAV_ITEMS, type RouteId } from '../lib/nav';
import { Badge } from './ui';
import { OfflineBanner } from './OfflineBanner';

interface ShellProps {
  route: RouteId;
  onNavigate: (route: RouteId) => void;
  theme: 'dark' | 'light';
  onToggleTheme: () => void;
  children: ReactNode;
}

export function Shell({ route, onNavigate, theme, onToggleTheme, children }: ShellProps) {
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const token = useApiTokenSummary();
  const live = api.mode === 'live';
  const selectedSeriesId = getSelectedSeriesId();
  const selectedEpisodeId = getSelectedEpisodeId();

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMobileOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const series = SERIES_LIST.find((s) => s.id === SESSION_CONTEXT.seriesId) ?? SERIES_LIST[0];
  const episode = series.episodes.find((e) => e.id === SESSION_CONTEXT.episodeId) ?? series.episodes[0];
  const gpu = GPU_LIST[0];
  const vramUsedGiB = (gpu.vramUsedMiB / 1024).toFixed(1);
  const vramTotalGiB = (gpu.vramTotalMiB / 1024).toFixed(1);
  const engineBusy = ENGINE_STATUS.state === 'busy';

  const go = (id: RouteId) => {
    onNavigate(id);
    setMobileOpen(false);
  };

  return (
    <div className={`shell ${collapsed ? 'shell-collapsed' : ''} ${mobileOpen ? 'shell-mobile-open' : ''}`}>
      <aside className={`sidebar ${mobileOpen ? 'is-open' : ''}`} aria-label="主導覽">
        <div className="sidebar-brand">
          <div className="brand-mark" aria-hidden="true">
            T
          </div>
          {!collapsed && (
            <div className="brand-text">
              <div className="brand-title">Tela Studio</div>
              <div className="brand-sub">本地影片生產工作台 · {APP_VERSION}</div>
            </div>
          )}
          <button
            type="button"
            className="icon-btn sidebar-collapse-btn"
            onClick={() => setCollapsed((c) => !c)}
            aria-label={collapsed ? '展開側欄' : '收合側欄'}
            title={collapsed ? '展開側欄' : '收合側欄'}
          >
            {collapsed ? '»' : '«'}
          </button>
          <button
            type="button"
            className="icon-btn sidebar-close-btn"
            onClick={() => setMobileOpen(false)}
            aria-label="關閉選單"
          >
            ✕
          </button>
        </div>

        <nav className="sidebar-nav">
          {NAV_GROUPS.map((group) => (
            <div className="nav-group" key={group}>
              {!collapsed && <div className="nav-group-title">{group}</div>}
              {NAV_ITEMS.filter((item) => item.group === group).map((item) => {
                const active = route === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    className={`nav-item ${active ? 'is-active' : ''}`}
                    onClick={() => go(item.id)}
                    title={`${item.index}. ${item.label} — ${item.hint}`}
                    aria-current={active ? 'page' : undefined}
                  >
                    <span className="nav-icon" aria-hidden="true">
                      {item.icon}
                    </span>
                    {!collapsed && (
                      <>
                        <span className="nav-label">
                          <span className="nav-index">{item.index}</span>
                          {item.label}
                        </span>
                        {item.priority && (
                          <span className={`nav-prio nav-prio-${item.priority === 'P1' ? 'p1' : 'launch'}`}>
                            {item.priority === 'P1' ? 'P1' : '上線'}
                          </span>
                        )}
                      </>
                    )}
                  </button>
                );
              })}
            </div>
          ))}
        </nav>

        <div className="sidebar-foot">
          {collapsed ? (
            <span className="foot-mini" title="根目錄 D:\TelaStudio（可由 TELA_WORKBENCH_ROOT 覆寫）">D:</span>
          ) : (
            <>
              <div className="foot-line">
                <span className="mono">D:\TelaStudio</span>
              </div>
              <div className="foot-line muted">根目錄不使用 C: · MVP 僅綁 127.0.0.1</div>
            </>
          )}
        </div>
      </aside>

      <div className="mobile-backdrop" onClick={() => setMobileOpen(false)} aria-hidden="true" />

      <div className="main-col">
        <header className="topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="icon-btn mobile-menu-btn"
              onClick={() => setMobileOpen(true)}
              aria-label="開啟選單"
            >
              ☰
            </button>
            {live ? (
              <div className="context-block">
                <div className="context-series">
                  <span className="context-kicker">目前系列</span>
                  <strong className="mono">{selectedSeriesId ?? '未選擇（Live）'}</strong>
                  <Badge tone="online">Live API</Badge>
                </div>
                <div className="context-episode">
                  <span className="context-kicker">集數</span>
                  <span className="mono">{selectedEpisodeId ?? '—'}</span>
                  <span className="ctx-sep">·</span>
                  <span className="muted">由系列頁選擇 · API base {api.baseUrl}</span>
                </div>
              </div>
            ) : (
              <div className="context-block">
                <div className="context-series">
                  <span className="context-kicker">目前系列</span>
                  <strong>{series.title}</strong>
                  <Badge tone={series.audioPolicy === 'native' ? 'ok' : series.audioPolicy === 'external_dub' ? 'info' : 'warn'}>
                    audio_policy: {series.audioPolicy}
                  </Badge>
                </div>
                <div className="context-episode">
                  <span className="context-kicker">集數</span>
                  <span className="mono">{episode.code}</span>
                  <span>{episode.title}</span>
                  <span className="ctx-sep">·</span>
                  <span className="muted">{series.frames} 幀 @ {series.fps}fps = 12.25s／段</span>
                </div>
              </div>
            )}
          </div>

          <div className="topbar-right">
            {live ? (
              <>
                <span className="status-pill" title="引擎狀態請見總覽頁 GET /engines">
                  <span className="dot dot-ok" aria-hidden="true" />
                  <span className="pill-label">引擎</span> 見總覽
                </span>
                <span className="status-pill" title="後端尚未提供 GPU／gpu_lease 欄位（後端待接）">
                  <span className="dot dot-warn" aria-hidden="true" />
                  <span className="pill-label">GPU</span> 後端待接
                </span>
                <span className="status-pill" title="後端尚未提供 C: 零寫入掃描端點（後端待接）">
                  <span className="dot dot-warn" aria-hidden="true" />
                  <span className="pill-label">C: 零寫入</span> 後端待接
                </span>
              </>
            ) : (
              <>
                <span className="status-pill" title={ENGINE_STATUS.probe}>
                  <span className={`dot ${engineBusy ? 'dot-busy' : 'dot-ok'}`} aria-hidden="true" />
                  <span className="pill-label">引擎</span> tela {ENGINE_STATUS.version}（{ENGINE_STATUS.abi}）· {engineBusy ? '忙碌' : '就緒'}
                </span>
                <span className="status-pill" title={`${gpu.name}｜${gpu.role}`}>
                  <span className="dot dot-ok" aria-hidden="true" />
                  <span className="pill-label">GPU</span> {gpu.utilPct}% · {vramUsedGiB}/{vramTotalGiB} GiB
                </span>
                <span className={`status-pill ${C_GUARD.state === 'ok' ? 'pill-ok' : 'pill-warn'}`} title={C_GUARD.jobObject}>
                  <span className={`dot ${C_GUARD.state === 'ok' ? 'dot-ok' : 'dot-warn'}`} aria-hidden="true" />
                  <span className="pill-label">C: 零寫入</span> {C_GUARD.state === 'ok' ? '正常' : '告警'} · 24h {C_GUARD.newFiles24h} 新檔
                </span>
              </>
            )}
            <span className="status-pill" title={`後端 base URL：${live ? api.baseUrl : SESSION_CONTEXT.backendUrl}`}>
              <span className={`dot ${api.mode === 'mock' ? 'dot-warn' : 'dot-ok'}`} aria-hidden="true" />
              <span className="pill-label">API</span> {api.mode === 'mock' ? 'Mock 模式' : `Live ${api.baseUrl}`}
            </span>
            {live ? (
              <span className="status-pill user-pill" title={`token 來源：${token.source}`}>
                <span className="avatar" aria-hidden="true">
                  ◍
                </span>
                <span className="user-name mono">{token.hasToken ? token.masked : '未設定 token'}</span>
                <Badge tone={token.hasToken ? 'ok' : 'warn'}>{token.source === 'localStorage' ? 'localStorage' : token.source === 'env' ? 'env' : '無'}</Badge>
              </span>
            ) : (
              <span className="status-pill user-pill" title={`${SESSION_CONTEXT.roleLabel}｜${SESSION_CONTEXT.tokenMasked}`}>
                <span className="avatar" aria-hidden="true">
                  {SESSION_CONTEXT.user.slice(0, 1).toUpperCase()}
                </span>
                <span className="user-name">{SESSION_CONTEXT.user}</span>
                <Badge tone="neutral">{SESSION_CONTEXT.role}</Badge>
              </span>
            )}
            <button
              type="button"
              className="icon-btn theme-btn"
              onClick={onToggleTheme}
              aria-label={theme === 'dark' ? '切換淺色主題' : '切換深色主題'}
              title={theme === 'dark' ? '切換淺色主題' : '切換深色主題'}
            >
              {theme === 'dark' ? '☀' : '☾'}
            </button>
          </div>
        </header>

        <main className="content">
          {live && <OfflineBanner />}
          {children}
        </main>
      </div>
    </div>
  );
}
