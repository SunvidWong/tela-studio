import { useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  PageHeader,
  Panel,
  Progress,
  StateBadge,
  StatTile,
  Table,
  type Column,
} from '../components/ui';
import { APPROVALS, C_GUARD, ENGINE_STATUS, GPU_LEASES, GPU_LIST, JOBS, REVIEW_QUEUE } from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { ApprovalRequest, GpuLease } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveOverviewPage } from './live/LiveOverviewPage';

export function OverviewPage(props: PageProps) {
  return api.mode === 'live' ? <LiveOverviewPage {...props} /> : <MockOverviewPage {...props} />;
}

function MockOverviewPage({ onNavigate }: PageProps) {
  const [paused, setPaused] = useState(false);
  const [approvals, setApprovals] = useState<ApprovalRequest[]>(APPROVALS);
  const [notice, pushNotice] = useNotice();

  const gpu0 = GPU_LIST[0];
  const activeJobs = JOBS.filter((j) => j.status === 'running' || j.status === 'queued');
  const pendingReviews = REVIEW_QUEUE.filter((r) => r.state === 'pending');
  const pendingApprovals = approvals.filter((a) => a.status === 'pending');

  const decide = (id: string, decision: 'approved' | 'rejected') => {
    setApprovals((list) => list.map((a) => (a.id === id ? { ...a, status: decision } : a)));
    pushNotice(`${id} 已標記為「${decision === 'approved' ? '核准' : '拒絕'}」（POST /approvals/${id}/${decision === 'approved' ? 'approve' : 'reject'}）`);
  };

  const leaseColumns: Column<GpuLease>[] = [
    { key: 'id', header: 'lease_id', render: (l) => <span className="mono">{l.id}</span> },
    {
      key: 'owner',
      header: '擁有者 / 任務',
      render: (l) => (
        <div>
          <div>
            <Badge tone={l.owner === 'trainer' ? 'p1' : 'info'}>{l.owner}</Badge> <span className="mono muted">{l.jobId}</span>
          </div>
          <div className="cell-sub">{l.gpu}</div>
        </div>
      ),
    },
    { key: 'vram', header: 'vram_mb', align: 'right', render: (l) => <span className="mono">{l.vramMb.toLocaleString()} MB</span> },
    {
      key: 'mode',
      header: 'mode / preemptible',
      render: (l) => (
        <div className="inline-tags">
          <Badge tone={l.mode === 'exclusive' ? 'warn' : 'neutral'}>{l.mode}</Badge>
          <Badge tone={l.preemptible ? 'info' : 'muted'}>{l.preemptible ? 'preemptible' : '不可搶佔'}</Badge>
        </div>
      ),
    },
    {
      key: 'heartbeat',
      header: 'heartbeat / TTL',
      render: (l) => (
        <span className={`mono ${l.heartbeatAgoSec > l.ttlSec ? 'text-danger' : ''}`}>
          {l.heartbeatAgoSec}s 前 / {l.ttlSec}s
        </span>
      ),
    },
    { key: 'state', header: '狀態', render: (l) => <StateBadge state={l.state} /> },
    {
      key: 'action',
      header: '',
      align: 'right',
      render: (l) =>
        l.state === 'active' || l.state === 'draining' ? (
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => pushNotice(`已向 gpu_lease 送出回收請求：${l.id}（等 heartbeat 到期或任務結束）`)}
          >
            回收
          </button>
        ) : (
          <span className="muted">—</span>
        ),
    },
  ];

  const approvalColumns: Column<ApprovalRequest>[] = [
    { key: 'id', header: 'id', render: (a) => <span className="mono">{a.id}</span> },
    {
      key: 'action',
      header: '高風險操作',
      render: (a) => (
        <div>
          <div className="cell-strong">{a.action}</div>
          <div className="cell-sub">{a.detail}</div>
        </div>
      ),
    },
    { key: 'requester', header: '申請者', render: (a) => <span className="mono small">{a.requester}</span> },
    { key: 'risk', header: '風險', render: (a) => <Badge tone={a.risk === '高' ? 'danger' : 'warn'}>{a.risk}</Badge> },
    { key: 'state', header: '狀態', render: (a) => <StateBadge state={a.status} /> },
    {
      key: 'ops',
      header: '',
      align: 'right',
      render: (a) =>
        a.status === 'pending' ? (
          <div className="inline-btns">
            <button type="button" className="btn btn-sm btn-primary" onClick={() => decide(a.id, 'approved')}>
              批准
            </button>
            <button type="button" className="btn btn-sm btn-danger" onClick={() => decide(a.id, 'rejected')}>
              拒絕
            </button>
          </div>
        ) : (
          <span className="muted">已處理</span>
        ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={1}
        title="總覽"
        priorities={['P0-MVP']}
        subtitle="GPU／gpu_lease 租約、佇列、待審、待審批與 C: 零寫入守衛；每個操作對應一個 /api/v1 端點。"
        actions={
          <>
            <button
              type="button"
              className={`btn ${paused ? 'btn-primary' : ''}`}
              onClick={() => {
                setPaused((p) => !p);
                pushNotice(paused ? '排程已恢復（mock：開始派工）' : '排程已暫停（mock：佇列保留、不派新渲染任務）');
              }}
            >
              {paused ? '▶ 恢復排程' : '⏸ 暫停排程'}
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已呼叫 POST /engines/tela-local/free：顯存釋放請求已送出（mock）')}>
              釋放顯存（/free）
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('C: 每日掃描完成：近 24h 新檔 0 個（pagefile／崩潰傾印不計）')}>
              重新掃描 C:
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      {paused && (
        <InfoNote tone="warn">
          排程已暫停：GPU 佇列保留、不會派新的 tela／VLM 任務；可隨時恢復。實際後端對應 <span className="mono">PATCH /scheduler</span>（規劃中）。
        </InfoNote>
      )}

      <div className="stat-grid">
        <StatTile
          label={`GPU 0 · ${gpu0.name}`}
          value={`${gpu0.utilPct}%`}
          hint={`顯存 ${(gpu0.vramUsedMiB / 1024).toFixed(1)} / ${(gpu0.vramTotalMiB / 1024).toFixed(1)} GiB · ${gpu0.temperatureC}°C`}
          tone={gpu0.utilPct > 80 ? 'ok' : 'warn'}
          icon="◈"
          onClick={() => onNavigate('models')}
        />
        <StatTile
          label="佇列"
          value={activeJobs.length}
          hint={`執行中 1 · 排隊 ${activeJobs.length - 1}（重做優先插隊）`}
          tone="info"
          icon="▶"
          onClick={() => onNavigate('jobs')}
        />
        <StatTile
          label="待審"
          value={pendingReviews.length}
          hint="Q2 ×2、Q3 ×1、Q0 ×1；影子期 100% 人工"
          tone={pendingReviews.length > 0 ? 'warn' : 'ok'}
          icon="✓"
          onClick={() => onNavigate('review')}
        />
        <StatTile
          label="待審批事項"
          value={pendingApprovals.length}
          hint="聲音克隆、外部 GPU 訓練匯出（approval_request）"
          tone={pendingApprovals.length > 0 ? 'warn' : 'ok'}
          icon="⚑"
          onClick={() => onNavigate('agent-api')}
        />
        <StatTile
          label="C: 零寫入守衛"
          value={C_GUARD.state === 'ok' ? '正常' : '告警'}
          hint={`每日掃描 ${C_GUARD.lastScanAt} · 24h 新檔 ${C_GUARD.newFiles24h} · Job Object 已啟用`}
          tone={C_GUARD.state === 'ok' ? 'ok' : 'danger'}
          icon="⛨"
          onClick={() => onNavigate('settings')}
        />
        <StatTile
          label="今日完成"
          value="2 集"
          hint="EP05、EP06 已交付；EP07 9 段審核中（已通過 7／待審 1／重做 1）"
          tone="ok"
          icon="★"
          onClick={() => onNavigate('series')}
        />
      </div>

      <div className="grid-2">
        <Panel
          title="GPU 與 gpu_lease 租約"
          subtitle="所有 GPU 工作（tela／Ollama／VLM／ACE-Step／TTS／訓練）統一申請租約；渲染中僅允許 <12 GB 輕任務並行。"
          padded={false}
        >
          <div className="gpu-cards">
            {GPU_LIST.map((g) => {
              const pct = Math.round((g.vramUsedMiB / g.vramTotalMiB) * 100);
              return (
                <div className="gpu-card" key={g.index}>
                  <div className="gpu-card-head">
                    <div>
                      <div className="cell-strong">
                        GPU {g.index} · {g.name}
                      </div>
                      <div className="cell-sub">{g.role}</div>
                    </div>
                    <Badge tone={g.index === 0 ? 'p0mvp' : 'neutral'}>{g.index === 0 ? '主生成卡' : '桌面／NVENC'}</Badge>
                  </div>
                  <div className="gpu-metrics">
                    <div>
                      <div className="metric-row">
                        <span>使用率</span>
                        <span className="mono">{g.utilPct}%</span>
                      </div>
                      <Progress value={g.utilPct} tone={g.utilPct > 80 ? 'ok' : 'info'} />
                    </div>
                    <div>
                      <div className="metric-row">
                        <span>顯存</span>
                        <span className="mono">
                          {(g.vramUsedMiB / 1024).toFixed(1)} / {(g.vramTotalMiB / 1024).toFixed(1)} GiB（{pct}%）
                        </span>
                      </div>
                      <Progress value={pct} tone={pct > 85 ? 'warn' : 'info'} />
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
          <Table
            columns={leaseColumns}
            rows={GPU_LEASES}
            rowKey={(l) => l.id}
            dense
            emptyText="目前沒有 gpu_lease 租約"
          />
          <div className="panel-foot-note">
            規則：訓練為 exclusive（先 drain、卸載 Ollama）；其餘為 shared 且 preemptible；lease 有 heartbeat／TTL，超時自動回收。
          </div>
        </Panel>

        <div className="stack">
          <Panel
            title="佇列與引擎健康"
            subtitle={`tela ${ENGINE_STATUS.version}（${ENGINE_STATUS.abi}）· ${ENGINE_STATUS.listen}`}
            actions={
              <button type="button" className="btn btn-sm" onClick={() => onNavigate('jobs')}>
                全部任務 →
              </button>
            }
          >
            <div className="engine-health">
              <div className="health-row">
                <span className="health-key">引擎狀態</span>
                <StateBadge state={ENGINE_STATUS.state} />
                <span className="mono muted">{ENGINE_STATUS.health}</span>
              </div>
              <div className="health-row">
                <span className="health-key">capability probe</span>
                <span>{ENGINE_STATUS.probe}</span>
              </div>
              <div className="health-row">
                <span className="health-key">doctor</span>
                <span>{ENGINE_STATUS.lastDoctor}</span>
              </div>
            </div>
            <div className="list-divider" />
            <div className="queue-list">
              {activeJobs.map((j) => (
                <div className="queue-item" key={j.id}>
                  <div className="queue-item-head">
                    <div className="inline-tags">
                      <Badge tone={j.kind === '重做' ? 'warn' : j.kind === '影片' ? 'info' : 'neutral'}>{j.kind}</Badge>
                      <span className="cell-strong">{j.target}</span>
                      <span className="mono muted">{j.id}</span>
                      <StateBadge state={j.status} />
                    </div>
                    <span className="mono small">
                      {j.status === 'running' ? `${j.elapsedSec}s 已耗時 · ETA ${j.etaSec}s` : `ETA ${j.etaSec}s · 優先級 ${j.priority}`}
                    </span>
                  </div>
                  <Progress value={j.progress} tone={j.status === 'running' ? 'info' : 'muted'} label={`${j.progress}%`} />
                  <div className="cell-sub">{j.note}</div>
                </div>
              ))}
            </div>
            <div className="list-divider" />
            <div className="model-status-row">
              <span className="health-key">Ollama／音訊模型</span>
              <div className="inline-tags">
                <Badge tone="ok" dot>qwen3.8:27b · 已載入 17 GB</Badge>
                <Badge tone="ok" dot>qwen3-vl:8b · 已載入 6.1 GB</Badge>
                <Badge tone="info" dot>Qwen3-TTS · 排空中</Badge>
                <Badge tone="neutral" dot>ACE-Step 1.5 · 閒置</Badge>
                <Badge tone="muted" dot>qwen4:35b-a3b · 未載入</Badge>
              </div>
            </div>
          </Panel>

          <Panel
            title="待審佇列"
            subtitle="Q0 擋渲染；Q1／Q1a 不擋；Q2 為 VLM 影子預審＋人工；Q3 只擋交付。"
            actions={
              <button type="button" className="btn btn-sm btn-primary" onClick={() => onNavigate('review')}>
                前往審核中心 →
              </button>
            }
          >
            {pendingReviews.length === 0 ? (
              <EmptyState title="目前沒有待審項目" description="新的審核事件會出現在這裡。" />
            ) : (
              <div className="review-mini-list">
                {pendingReviews.map((r) => (
                  <button type="button" key={r.id} className="review-mini" onClick={() => onNavigate('review')}>
                    <span className="gate-chip">{r.gate}</span>
                    <span className="review-mini-main">
                      <span className="cell-strong">{r.title}</span>
                      <span className="cell-sub">
                        {r.subjectType} · subject_id {r.subjectId} · expected_version {r.version} · 判定衝突回 409
                      </span>
                    </span>
                    <StateBadge state={r.state} />
                  </button>
                ))}
              </div>
            )}
          </Panel>
        </div>
      </div>

      <Panel
        title="待審批事項（approval_request）"
        subtitle="外部 GPU 匯出、聲音克隆、訓練等高風險操作除 scope 外需 owner 網頁確認；admin token 僅 REST／本機。"
        padded={false}
      >
        <Table
          columns={approvalColumns}
          rows={approvals}
          rowKey={(a) => a.id}
          dense
          emptyText="沒有審批事項"
        />
      </Panel>

      <Panel title="C: 零寫入守衛與系統提示" subtitle={`上次掃描 ${C_GUARD.lastScanAt} · 狀態 ${C_GUARD.state}`}>
        <div className="guard-grid">
          <div className="guard-card">
            <div className="guard-title">
              <Badge tone="ok" dot>24h 掃描：{C_GUARD.newFiles24h} 個新檔</Badge>
            </div>
            <div className="cell-sub">掃描目錄：{C_GUARD.scannedDirs.join('、')}</div>
            <div className="cell-sub">排除：{C_GUARD.excluded}</div>
          </div>
          <div className="guard-card">
            <div className="guard-title">
              <Badge tone="ok" dot>{C_GUARD.jobObject}</Badge>
            </div>
            <div className="cell-sub">
              子行程統一注入 TMP／TEMP、HF_HOME、TORCH_HOME、CUDA_CACHE_PATH、TRITON_CACHE_DIR、PYTHONPYCACHEPREFIX、PIP_CACHE_DIR、npm_config_cache、OLLAMA_MODELS、H3_MODELS、H3_CACHE、TELA_OUTPUT_DIR → 全部指向 <tela-root>。
            </div>
          </div>
          <div className="guard-card">
            <div className="guard-title">
              <Badge tone="info" dot>MVP 僅綁 127.0.0.1 ＋ Agent A 同機</Badge>
            </div>
            <div className="cell-sub">
              區網開放與 TLS 列上線版；所有寫入帶 Idempotency-Key／expected_version，狀態與事件同一交易。
            </div>
          </div>
        </div>
        <ActionRow>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('settings')}>
            查看 env 注入清單 →
          </button>
          <button type="button" className="btn btn-sm" onClick={() => onNavigate('agent-api')}>
            查看審批佇列與 Agent 連線 →
          </button>
          <button type="button" className="btn btn-sm" onClick={() => pushNotice('已排入 VLM 影子預審：EP07-03 v4（qwen3-vl:8b，僅記錄建議）')}>
            觸發 VLM 影子預審
          </button>
        </ActionRow>
      </Panel>
    </div>
  );
}
