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
  Tabs,
  type Column,
} from '../components/ui';
import { JOBS } from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { GenerationJob } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveJobsPage } from './live/LiveJobsPage';

type Filter = 'all' | 'running' | 'queued' | 'done' | 'parked' | 'failed' | 'cancelled';

export function JobsPage(props: PageProps) {
  return api.mode === 'live' ? <LiveJobsPage {...props} /> : <MockJobsPage {...props} />;
}

function MockJobsPage(_props: PageProps) {
  const [jobs, setJobs] = useState<GenerationJob[]>(JOBS.map((j) => ({ ...j })));
  const [filter, setFilter] = useState<Filter>('all');
  const [notice, pushNotice] = useNotice();

  const counts: Record<Filter, number> = {
    all: jobs.length,
    running: jobs.filter((j) => j.status === 'running').length,
    queued: jobs.filter((j) => j.status === 'queued').length,
    done: jobs.filter((j) => j.status === 'done').length,
    parked: jobs.filter((j) => j.status === 'parked').length,
    failed: jobs.filter((j) => j.status === 'failed').length,
    cancelled: jobs.filter((j) => j.status === 'cancelled').length,
  };

  const visible = filter === 'all' ? jobs : jobs.filter((j) => j.status === filter);
  const parkedJob = jobs.find((j) => j.status === 'parked');

  const patch = (id: string, patchObj: Partial<GenerationJob>) => {
    setJobs((list) => list.map((j) => (j.id === id ? { ...j, ...patchObj } : j)));
  };

  const cancel = (j: GenerationJob) => {
    patch(j.id, { status: 'cancelled', note: '使用者取消（Windows Job Object 終止整個子行程樹，避免孤兒佔 VRAM）' });
    pushNotice(`已取消 ${j.id}（mock POST /jobs/${j.id}/cancel；Job Object 終止子行程樹）`);
  };

  const bump = (j: GenerationJob) => {
    patch(j.id, { priority: 10 });
    pushNotice(`已插隊 ${j.id}：優先級 ${j.priority} → 10（mock PATCH /jobs/${j.id}；重做任務優先插隊）`);
  };

  const retry = (j: GenerationJob) => {
    patch(j.id, { status: 'queued', progress: 0, elapsedSec: 0, etaSec: 210, attempts: j.attempts + 1, error: undefined, note: '重試已排入佇列（重啟後先對帳再重排，避免重複耗 GPU）' });
    pushNotice(`已重新排入 ${j.id}（mock；先做孤兒檔對帳再決定是否重跑）`);
  };

  const resumeParked = (j: GenerationJob) => {
    patch(j.id, { status: 'queued', progress: 0, elapsedSec: 0, etaSec: 210, note: '人工解除擱置 → 重新排入佇列' });
    pushNotice(`已解除 ${j.id} 擱置狀態（mock；parked → queued）`);
  };

  const columns: Column<GenerationJob>[] = [
    {
      key: 'id',
      header: 'job / 目標',
      render: (j) => (
        <div>
          <div className="cell-strong">
            <span className="mono">{j.id}</span> · {j.target}
          </div>
          <div className="cell-sub">{j.note}</div>
        </div>
      ),
    },
    { key: 'kind', header: '類型', render: (j) => <Badge tone={j.kind === '重做' ? 'warn' : j.kind === '影片' ? 'info' : j.kind === '訓練' ? 'p1' : 'neutral'}>{j.kind}</Badge> },
    {
      key: 'status',
      header: '狀態',
      render: (j) => (
        <div>
          <StateBadge state={j.status} />
          {j.attempts > 0 && <div className="cell-sub">attempts {j.attempts}</div>}
        </div>
      ),
    },
    {
      key: 'progress',
      header: '進度 / ETA',
      width: '210px',
      render: (j) => (
        <div>
          <Progress value={j.progress} tone={j.status === 'running' ? 'info' : j.status === 'failed' || j.status === 'parked' ? 'danger' : 'ok'} label={`${j.progress}%`} />
          <div className="cell-sub mono">
            {j.elapsedSec}s 已耗時 · {j.etaSec > 0 ? `ETA ${j.etaSec}s` : '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'engine',
      header: '引擎 / seed / sidecar',
      render: (j) => (
        <div>
          <div className="small">{j.engine}</div>
          <div className="cell-sub mono">
            seed {j.seed} · ckpt {j.checkpoint}
          </div>
          <div className="cell-sub mono">idem {j.idempotencyKey}</div>
        </div>
      ),
    },
    { key: 'prio', header: '優先級', align: 'center', render: (j) => <span className="mono">{j.priority}</span> },
    {
      key: 'ops',
      header: '操作',
      align: 'right',
      render: (j) => (
        <div className="inline-btns">
          {j.status === 'running' && (
            <button type="button" className="btn btn-sm btn-danger" onClick={() => cancel(j)}>
              取消
            </button>
          )}
          {j.status === 'queued' && (
            <>
              <button type="button" className="btn btn-sm" onClick={() => bump(j)}>
                插隊
              </button>
              <button type="button" className="btn btn-sm btn-danger" onClick={() => cancel(j)}>
                取消
              </button>
            </>
          )}
          {j.status === 'parked' && (
            <button type="button" className="btn btn-sm btn-primary" onClick={() => resumeParked(j)}>
              解除擱置
            </button>
          )}
          {(j.status === 'cancelled' || j.status === 'failed') && (
            <button type="button" className="btn btn-sm" onClick={() => retry(j)}>
              重試
            </button>
          )}
          {j.status === 'done' && <span className="muted">—</span>}
        </div>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={6}
        title="生成任務"
        priorities={['P0-MVP']}
        subtitle="首幀、影片、重做、VLM 預審、音樂、TTS 與訓練任務；即時進度／已耗時與估時、sidecar 重現參數、seed lineage、idempotency key。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => pushNotice('已送出 POST /renders 批次 9 個任務（idempotency key 已帶；mock）')}>
              ＋ 批次提交生成
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已重新對帳：執行中任務與輸出目錄比對完成，0 個孤兒檔（mock）')}>
              孤兒檔對帳
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('parked 處理原則：不做「耗盡重做次數就自動放行」；請選改提示詞／換首幀／人工處理（mock）')}>
              parked 說明
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <div className="stat-grid stat-grid-5">
        <StatTile label="執行中" value={counts.running} hint="job_5521 EP07-03 v4 · 62%" tone="info" icon="▶" />
        <StatTile label="排隊中" value={counts.queued} hint="重做 job_5523 優先級 9 插隊" tone="warn" icon="≡" />
        <StatTile label="已完成" value={counts.done} hint="影片、VLM 預審、音樂、TTS" tone="ok" icon="✓" />
        <StatTile label="擱置 parked" value={counts.parked} hint="job_5518：tela 連續失敗 3 次 → 待裁決" tone={counts.parked > 0 ? 'danger' : 'ok'} icon="⏸" />
        <StatTile label="已取消" value={counts.cancelled} hint="job_5515 訓練 eval（checkpoint 保留可 resume）" tone="neutral" icon="✕" />
      </div>

      <Tabs
        items={[
          { id: 'all', label: '全部', count: counts.all },
          { id: 'running', label: '執行中', count: counts.running },
          { id: 'queued', label: '排隊中', count: counts.queued },
          { id: 'done', label: '已完成', count: counts.done },
          { id: 'parked', label: '擱置 parked', count: counts.parked },
          { id: 'failed', label: '失敗', count: counts.failed },
          { id: 'cancelled', label: '已取消', count: counts.cancelled },
        ]}
        active={filter}
        onChange={(id) => setFilter(id as Filter)}
      />

      <Panel
        title="任務列表（GET /jobs）"
        subtitle="任務狀態：queued → running → done／failed；連續失敗 3 次擱置 parked；取消以 Job Object 終止整棵子行程樹。"
        padded={false}
      >
        {visible.length === 0 ? (
          <EmptyState icon="◇" title="這個篩選條件沒有任務" description="切換上方分頁查看其他狀態。" />
        ) : (
          <Table columns={columns} rows={visible} rowKey={(j) => j.id} />
        )}
      </Panel>

      <div className="grid-2">
        <Panel title="排程器規則（摘要）" subtitle="優先級佇列（隨等待時間老化）→ 同檢查點分組 → 集數順序；GPU 永不空等。">
          <ul className="plain-list">
            <li>重做任務優先插隊；沒有「提示詞已就緒」的鏡頭時，先做後面幾集的首幀（上限 N 集）。</li>
            <li>同一批任務按模型／檢查點分組排程，避免反覆切換；每次生成寫 sidecar JSON（引擎、檢查點、LoRA、取樣、種子、耗時、輸出）。</li>
            <li>gpu_lease：每個 GPU job 宣告 vram_mb、mode=shared|exclusive、preemptible；渲染中只允許 &lt;12 GB 輕任務並行。</li>
            <li>Resolve 重度剪輯時暫停派新渲染任務；Whisper 走 CPU（40 核）；縮圖／聯絡表／NVENC 用 GTX 1660 Ti。</li>
            <li>失敗重試 3 次後擱置 parked（不自動放行）；服務重啟先對帳再重排。</li>
            <li>訓練 job 為 exclusive：先 drain、卸載 Ollama；可用夜間窗口 00:00–06:00。</li>
          </ul>
          <InfoNote tone="info">
            預估時間 ETA 以已耗時＋歷史估時計算；若引擎不提供進度事件，改以解析 <span className="mono">render</span> 子行程輸出。
          </InfoNote>
        </Panel>

        <Panel
          title="parked 待裁決"
          subtitle="第 2 次仍退回或連續失敗 3 次 → 依原因選策略；不做耗盡重做次數自動放行。"
          actions={parkedJob ? <Badge tone="danger">{parkedJob.id}</Badge> : <Badge tone="ok">無</Badge>}
        >
          {parkedJob ? (
            <>
              <div className="parked-box">
                <div className="cell-strong">
                  {parkedJob.target} · {parkedJob.engine}
                </div>
                <div className="text-danger">{parkedJob.error}</div>
                <div className="cell-sub">{parkedJob.note}</div>
                <div className="cell-sub mono">idem {parkedJob.idempotencyKey} · seed {parkedJob.seed} · attempts {parkedJob.attempts}</div>
              </div>
              <ActionRow>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已送 prompt.rewrite 改寫 ${parkedJob.target} 提示詞（mock）`)}>
                  改提示詞重寫
                </button>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已建立 ${parkedJob.target} 換首幀任務（舊影片改名保留，判定 stale）`)}>
                  換首幀
                </button>
                <button type="button" className="btn btn-sm btn-primary" onClick={() => resumeParked(parkedJob)}>
                  重試（重排佇列）
                </button>
                <button type="button" className="btn btn-sm btn-danger" onClick={() => pushNotice(`已將 ${parkedJob.id} 標記為人工結案（mock；版本與 log 全數保留）`)}>
                  人工結案
                </button>
              </ActionRow>
            </>
          ) : (
            <EmptyState icon="✓" title="目前沒有 parked 任務" description="所有失敗或退回任務都已處理。" />
          )}
        </Panel>
      </div>
    </div>
  );
}
