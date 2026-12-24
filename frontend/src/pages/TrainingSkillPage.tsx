import { useState } from 'react';
import {
  ActionRow,
  Badge,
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
import { DATASETS, SKILL_VERSIONS, TRAINERS, TRAINING_JOBS } from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { DatasetItem, SkillVersion, TrainingJob } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveTrainingSkillPage } from './live/LiveTrainingSkillPage';

type TabId = 'datasets' | 'trainers' | 'jobs' | 'eval' | 'skills';

export function TrainingSkillPage(props: PageProps) {
  return api.mode === 'live' ? <LiveTrainingSkillPage {...props} /> : <MockTrainingSkillPage {...props} />;
}

function MockTrainingSkillPage({ onNavigate }: PageProps) {
  const [tab, setTab] = useState<TabId>('datasets');
  const [datasets, setDatasets] = useState<DatasetItem[]>(DATASETS.map((d) => ({ ...d })));
  const [trainerId, setTrainerId] = useState(TRAINERS.find((t) => t.recommended)?.id ?? TRAINERS[0].id);
  const [jobs, setJobs] = useState<TrainingJob[]>(TRAINING_JOBS.map((j) => ({ ...j })));
  const [skills, setSkills] = useState<SkillVersion[]>(SKILL_VERSIONS.map((s) => ({ ...s })));
  const [blindReviewed, setBlindReviewed] = useState(12);
  const [notice, pushNotice] = useNotice();

  const selectedTrainer = TRAINERS.find((t) => t.id === trainerId) ?? TRAINERS[0];
  const runningJob = jobs.find((j) => j.status === 'running');
  const candidateSkill = skills.find((s) => s.state === 'candidate') ?? skills[0];

  const snapshot = (d: DatasetItem) => {
    const hash = `sha256:${Math.random().toString(16).slice(2, 10)}…${Math.random().toString(16).slice(2, 6)}`;
    setDatasets((list) => list.map((x) => (x.id === d.id ? { ...x, state: 'snapshot', manifestHash: hash } : x)));
    pushNotice(`已建立不可變資料集快照 ${d.id}：manifest ${hash}（dedup／sha256／train-val split／授權；mock POST /training/datasets/${d.id}/snapshot）`);
  };

  const datasetColumns: Column<DatasetItem>[] = [
    {
      key: 'name',
      header: '資料集',
      render: (d) => (
        <div>
          <div className="cell-strong">{d.name}</div>
          <div className="cell-sub">{d.source}</div>
        </div>
      ),
    },
    { key: 'items', header: '項目數', align: 'right', render: (d) => <span className="mono">{d.items}</span> },
    {
      key: 'approved',
      header: '只含核准素材',
      render: (d) => (
        <div className="inline-tags">
          <Badge tone={d.approvedOnly ? 'ok' : 'danger'}>{d.approvedOnly ? '是' : '否'}</Badge>
          <Badge tone="neutral">負樣本 {d.negativeSamples}</Badge>
        </div>
      ),
    },
    { key: 'split', header: 'split', render: (d) => <span className="mono small">{d.split}</span> },
    { key: 'hash', header: 'manifest hash', render: (d) => <span className="mono small">{d.manifestHash}</span> },
    { key: 'state', header: '狀態', render: (d) => <StateBadge state={d.state} /> },
    { key: 'at', header: '建立時間', render: (d) => <span className="mono small">{d.createdAt}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (d) => (
        <div className="inline-btns">
          {d.state === 'draft' && (
            <button type="button" className="btn btn-sm btn-primary" onClick={() => snapshot(d)}>
              建立快照
            </button>
          )}
          {d.state !== 'draft' && (
            <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已匯出外部訓練包 ${d.id}（mock；需 approval_request 人工審批與 owner 明確啟動）`)}>
              匯出訓練包
            </button>
          )}
        </div>
      ),
    },
  ];

  const jobColumns: Column<TrainingJob>[] = [
    {
      key: 'id',
      header: 'job / skill',
      render: (j) => (
        <div>
          <div className="mono cell-strong">{j.id}</div>
          <div className="cell-sub">{j.skill} · {j.trainer}</div>
        </div>
      ),
    },
    { key: 'state', header: '狀態', render: (j) => <StateBadge state={j.status} /> },
    {
      key: 'progress',
      header: '進度 / epoch / loss',
      width: '200px',
      render: (j) => (
        <div>
          <Progress value={j.progress} tone={j.status === 'running' ? 'info' : j.status === 'failed' ? 'danger' : 'ok'} label={`${j.progress}%`} />
          <div className="cell-sub mono">
            epoch {j.epoch}/{j.epochs} · loss {j.loss} · lr {j.lr}
          </div>
        </div>
      ),
    },
    {
      key: 'ckpt',
      header: 'checkpoint / resume',
      render: (j) => (
        <div>
          <div className="mono small">{j.checkpoint}</div>
          <div className="cell-sub">{j.resume ? '可 resume' : '不支援 resume'}</div>
        </div>
      ),
    },
    {
      key: 'gpu',
      header: 'GPU / 資料集',
      render: (j) => (
        <div>
          <Badge tone="warn">{j.gpuMode} gpu_lease</Badge>
          <div className="cell-sub mono">{j.datasetHash}</div>
        </div>
      ),
    },
    { key: 'note', header: '備註', render: (j) => <span className="cell-sub">{j.note ?? '—'}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (j) =>
        j.status === 'running' || j.status === 'queued' ? (
          <button
            type="button"
            className="btn btn-sm btn-danger"
            onClick={() => {
              setJobs((list) => list.map((x) => (x.id === j.id ? { ...x, status: 'cancelled', note: `已取消；checkpoint ${x.checkpoint} 保留可 resume` } : x)));
              pushNotice(`已取消訓練 job ${j.id}（mock POST /training/jobs/${j.id}/cancel；checkpoint 保留）`);
            }}
          >
            取消
          </button>
        ) : (
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              setJobs((list) => list.map((x) => (x.id === j.id ? { ...x, status: 'queued', note: `從 checkpoint ${x.checkpoint} 續跑（resume）` } : x)));
              pushNotice(`已從 checkpoint ${j.checkpoint} 續跑 ${j.id}（mock；訓練 job 失敗可從 checkpoint 續跑）`);
            }}
          >
            {j.resume ? 'resume' : '重跑'}
          </button>
        ),
    },
  ];

  const skillColumns: Column<SkillVersion>[] = [
    {
      key: 'name',
      header: 'Skill / semver',
      render: (s) => (
        <div>
          <div className="cell-strong">{s.name}</div>
          <div className="cell-sub mono">v{s.version} · {s.state === 'promoted' ? '已 promote' : s.state === 'candidate' ? '候選（未 promote）' : '已退役'}</div>
        </div>
      ),
    },
    {
      key: 'trigger',
      header: 'trigger_word',
      render: (s) => (
        <div className="inline-tags">
          <Badge tone={s.triggerConflict ? 'danger' : 'ok'}>{s.triggerWord}</Badge>
          <span className="cell-sub">{s.triggerConflict ? '與既有 3dsrx 衝突' : '無衝突'}</span>
        </div>
      ),
    },
    { key: 'strength', header: 'recommended_strength', render: (s) => <span className="mono small">{s.recommendedStrength}</span> },
    { key: 'engine', header: 'compatible_engine', render: (s) => <span className="small">{s.compatibleEngine}</span> },
    {
      key: 'eval',
      header: '留出集評估',
      render: (s) => (
        <div>
          <div className="small">{s.evalScore}</div>
          <div className="cell-sub">基準 {s.baselineScore}</div>
        </div>
      ),
    },
    { key: 'state', header: '狀態', render: (s) => <StateBadge state={s.state} /> },
    {
      key: 'failures',
      header: 'known_failures',
      render: (s) => (
        <ul className="mini-list">
          {s.knownFailures.map((f) => (
            <li key={f}>{f}</li>
          ))}
        </ul>
      ),
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (s) => (
        <div className="inline-btns">
          {s.state === 'candidate' && !s.triggerConflict && (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => {
                setSkills((list) => list.map((x) => (x.id === s.id ? { ...x, state: 'promoted' } : x)));
                pushNotice(`已 promote ${s.name} v${s.version}（mock POST /training/skills/${s.id}/promote；需通過留出集評估與人工確認，之後才能被路由與提示詞引用）`);
              }}
            >
              promote
            </button>
          )}
          {s.state === 'promoted' && (
            <>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => {
                  setSkills((list) => list.map((x) => (x.id === s.id ? { ...x, baked: true } : x)));
                  pushNotice(`已呼叫 tela quantize --lora 烘焙 ${s.name} v${s.version}（mock POST /training/skills/${s.id}/bake）`);
                }}
              >
                {s.baked ? '已烘焙 ✓' : 'bake（quantize --lora）'}
              </button>
              <button
                type="button"
                className="btn btn-sm btn-danger"
                onClick={() => {
                  setSkills((list) => list.map((x) => (x.id === s.id ? { ...x, state: 'retired' } : x)));
                  pushNotice(`已退役 ${s.name} v${s.version}（skill.retired 事件；舊版保留可回溯）`);
                }}
              >
                retire
              </button>
            </>
          )}
        </div>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={14}
        title="訓練 Skill 工坊"
        priorities={['P1']}
        subtitle="Training Skill：只從核准素材建立不可變資料集快照（dedup／sha256／split／授權）→ 外部 trainer 執行 LoRA → 留出集評估＋A/B 盲審 → promote／bake。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => pushNotice('MVP 只做資料集快照／匯出 hook；訓練 job 與 trainer adapter 列 P1（已建 voice_profile／audio_asset／approval_request 表 schema）')}>
              MVP 範圍說明
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已開啟新資料集向導（mock POST /training/datasets：只允許已核准首幀／影片／角色卡／音訊）')}>
              ＋ 新資料集
            </button>
            <button type="button" className="btn btn-primary" onClick={() => pushNotice(`已建立訓練 job：${selectedTrainer.name} · exclusive gpu_lease（先 drain、卸載 Ollama；夜間窗口 00:00–06:00；mock）`)}>
              啟動訓練 job
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />
      <InfoNote tone="info">
        mock 模式：此頁保留 mock.ts 展示（不發網路請求）；切換 VITE_API_MODE=live 後改走 /training/datasets（items／snapshot／manifest）、/training/jobs（cancel／retry／eval／checkpoints）、/training/skills（promote／bake／retire／export），目前為 fake trainer／adapters（見 LiveTrainingSkillPage）。
      </InfoNote>

      <InfoNote tone="warn">
        <strong>P1 模組</strong>：MVP 先做資料集快照／匯出 hook；訓練服務在 P1 落地。所有資料只來自核准素材（<span className="mono">dataset_item.source_review_id</span>、排除 pass-flagged 與重做過的片、已退回片另存負樣本評估集）；trainer 在 <span className="mono">D:\TelaStudio\tools</span> 獨立 venv 執行並鎖定版本／checksum。
      </InfoNote>

      <div className="stat-grid stat-grid-4">
        <StatTile label="資料集" value={`${datasets.length} 個`} hint={`已快照 ${datasets.filter((d) => d.state === 'snapshot').length} · 草稿 ${datasets.filter((d) => d.state === 'draft').length}`} tone="p1" icon="▤" />
        <StatTile label="訓練 job" value={`${jobs.length} 筆`} hint={runningJob ? `執行中 ${runningJob.id} · ${runningJob.progress}%（${runningJob.epoch}/${runningJob.epochs} epoch）` : '目前無執行中 job'} tone={runningJob ? 'info' : 'neutral'} icon="✦" />
        <StatTile label="Trainer adapter" value={`${TRAINERS.length} 個`} hint={`建議：${TRAINERS.find((t) => t.recommended)?.name ?? '—'}`} tone="p1" icon="⚙" />
        <StatTile label="A/B 盲審" value={`${blindReviewed} / 20`} hint="留出集 10–20 提示＋固定 seed；不由訓練模型自評" tone="warn" icon="◐" onClick={() => setTab('eval')} />
      </div>

      <Tabs
        items={[
          { id: 'datasets', label: '資料集與 manifest', count: datasets.length },
          { id: 'trainers', label: 'Trainer 選擇', count: TRAINERS.length },
          { id: 'jobs', label: '訓練 job／checkpoint', count: jobs.length },
          { id: 'eval', label: '評估與 A/B' },
          { id: 'skills', label: 'Skill 版本與 promote', count: skills.length },
        ]}
        active={tab}
        onChange={(id) => setTab(id as TabId)}
      />

      {tab === 'datasets' && (
        <>
          <Panel title="資料集（GET／POST /training/datasets）" subtitle="不可變快照：dedup、sha256、train/val split、授權／同意紀錄、manifest；排除 pass-flagged 與重做過的片。" padded={false}>
            <Table columns={datasetColumns} rows={datasets} rowKey={(d) => d.id} />
          </Panel>
          <div className="grid-2">
            <Panel title="快照規則" subtitle="可重現性：Dataset hash＋config＋LoRA checksum。">
              <ul className="plain-list">
                <li>只允許已核准首幀／影片／角色卡／音訊；每筆 <span className="mono">dataset_item.source_review_id</span> 指向核准審核紀錄。</li>
                <li>排除 <span className="mono">pass-flagged</span> 與重做過的片；已退回片另存負樣本評估集。</li>
                <li>dedup＋sha256；train/val split 固定；授權／同意紀錄一併寫入 manifest。</li>
                <li>manifest hash 不可變；外部匯出需 <span className="mono">approval_request</span> 人工審批與 owner 明確啟動。</li>
              </ul>
            </Panel>
            <Panel title="自動標註＋人工修訂" subtitle="本地／線上 LLM／VLM 自動標註，人工確認後才進訓練集。">
              <div className="kv-grid kv-single">
                <div className="kv">
                  <span className="kv-key">自動標註模型</span>
                  <span className="kv-val">qwen3-vl:8b（本地，影子）／Qwen3.8-Omni-Flash（需白名單與預算）</span>
                </div>
                <div className="kv">
                  <span className="kv-key">caption 修訂</span>
                  <span className="kv-val">48 / 128 筆已人工確認（37.5%）</span>
                </div>
                <div className="kv">
                  <span className="kv-key">來源</span>
                  <span className="kv-val">EP05–EP07 核准首幀、角色卡參考圖、AI 生成音訊（local_mit）</span>
                </div>
              </div>
              <Progress value={37.5} tone="info" label="caption 人工確認進度" />
              <ActionRow>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice('已開啟 caption 編輯器（mock；人工修訂後才可建立快照）')}>
                  編輯 caption
                </button>
                <button type="button" className="btn btn-sm" onClick={() => onNavigate('assets')}>
                  前往資產庫 →
                </button>
              </ActionRow>
            </Panel>
          </div>
        </>
      )}

      {tab === 'trainers' && (
        <>
          <Panel
            title="Trainer adapter 介面（prepare(dataset)→config、run→progress/checkpoint、resume、export→skill）"
            subtitle="輸出 env.lock（pip freeze／commit／CUDA）；在 D:\TelaStudio\tools 獨立 venv 執行；禁止任意下載執行。"
          >
            <div className="trainer-grid">
              {TRAINERS.map((t) => (
                <button
                  type="button"
                  key={t.id}
                  className={`trainer-card ${t.id === trainerId ? 'is-active' : ''}`}
                  onClick={() => setTrainerId(t.id)}
                  aria-pressed={t.id === trainerId}
                >
                  <div className="trainer-head">
                    <div>
                      <div className="cell-strong">{t.name}</div>
                      <div className="cell-sub">{t.target}</div>
                    </div>
                    <div className="inline-tags">
                      {t.recommended && <Badge tone="ok">建議</Badge>}
                      <StateBadge state={t.state} />
                    </div>
                  </div>
                  <div className="trainer-meta">
                    <div className="cell-sub mono">version {t.version}</div>
                    <div className="cell-sub mono">checksum {t.checksum}</div>
                  </div>
                  <div className="cell-sub">{t.vramNote}</div>
                </button>
              ))}
            </div>
            <InfoNote tone={selectedTrainer.state === 'blocked' ? 'danger' : selectedTrainer.state === 'needs_offload' ? 'warn' : 'ok'}>
              已選 trainer：<strong>{selectedTrainer.name}</strong> — {selectedTrainer.vramNote}。訓練為 exclusive gpu_lease：先 drain 再卸載 Ollama 大模型（keep_alive 到期或主動卸載），支援 checkpoint/resume；H3 原始 BF16 約 144 GB 超過 83.6 GB，需 QLoRA／4-bit／CPU offload，或改匯出外部 GPU 訓練包。
            </InfoNote>
            <ActionRow>
              <button type="button" className="btn btn-primary" onClick={() => pushNotice(`已用 ${selectedTrainer.name} 啟動訓練 job：dataset ds_001 · config 鎖定 · env.lock 已寫入（mock）`)}>
                用此 trainer 啟動訓練
              </button>
              <button type="button" className="btn" onClick={() => pushNotice(`已匯出 ${selectedTrainer.name} 的 env.lock 與 config（mock；需 approval_request 才能外送）`)}>
                檢視 env.lock
              </button>
              <button type="button" className="btn" onClick={() => onNavigate('agent-api')}>
                前往審批佇列 →
              </button>
            </ActionRow>
          </Panel>
        </>
      )}

      {tab === 'jobs' && (
        <>
          <Panel title="訓練 job 佇列（GET /training/jobs）" subtitle="獨立 GPU 佇列（exclusive）、checkpoint/resume、logs 寫入 D:\TelaStudio\training\runs\<job>\logs。" padded={false}>
            <Table columns={jobColumns} rows={jobs} rowKey={(j) => j.id} />
          </Panel>
          <div className="grid-2">
            <Panel title={runningJob ? `目前訓練：${runningJob.id}（${runningJob.progress}%）` : '目前沒有執行中的訓練 job'} subtitle="loss／metrics 每 N step 寫入；checkpoint 保留可 resume。">
              {runningJob ? (
                <>
                  <div className="train-metrics">
                    <StatTile label="loss" value={String(runningJob.loss)} hint={`lr ${runningJob.lr}`} tone="info" icon="↓" />
                    <StatTile label="epoch" value={`${runningJob.epoch} / ${runningJob.epochs}`} hint={`checkpoint ${runningJob.checkpoint}`} tone="info" icon="◷" />
                    <StatTile label="GPU 模式" value="exclusive" hint="gpu_lease：先 drain、卸載 Ollama" tone="warn" icon="◈" />
                  </div>
                  <Progress value={runningJob.progress} tone="info" label={`${runningJob.progress}% · 約 42 分鐘剩餘`} />
                  <pre className="code-block">{`[12:01:02] epoch 4/6 step 120/200  loss=0.0412  lr=1e-4  vram=39.8GB
[12:01:04] eval sample 8/20  saved: D:\\TelaStudio\\training\\runs\\trj_201\\samples
[12:01:06] checkpoint saved: step-0120 (resume ok)`}</pre>
                </>
              ) : (
                <div className="cell-sub">啟動訓練後會顯示 loss／metrics、樣本輸出與 checkpoint。</div>
              )}
            </Panel>
            <Panel title="訓練期間的 GPU 規則" subtitle="訓練 job 獨佔 GPU；不影響生產排程（夜間窗口）。">
              <ul className="plain-list">
                <li>訓練為 <span className="mono">exclusive</span> gpu_lease：先 drain 正在跑的 tela／VLM／TTS，再卸載 Ollama 大文字模型。</li>
                <li>可設夜間窗口 00:00–06:00；白天不得搶佔生成排程。</li>
                <li>失敗可從 checkpoint 續跑；logs 寫入 <span className="mono">D:\TelaStudio\training\runs\&lt;job&gt;\logs</span>。</li>
                <li>資料集與模型卡可追溯（license、dataset hash、config hash、LoRA checksum）。</li>
                <li>外部 GPU 訓練包匯出需 <span className="mono">approval_request</span>（owner 明確啟動）與 <span className="mono">train</span> scope。</li>
              </ul>
            </Panel>
          </div>
        </>
      )}

      {tab === 'eval' && (
        <div className="grid-2">
          <Panel
            title="留出集評估與 A/B 盲審"
            subtitle="固定 10–20 提示＋seed；A/B 人工盲審（不由訓練模型自評）；勝過基準才可 promote。"
          >
            <div className="kv-grid kv-single">
              <div className="kv">
                <span className="kv-key">留出集</span>
                <span className="kv-val">16 個固定提示 × 固定 seed（EP07 留出 9 段 + 角色卡測試 7 組）</span>
              </div>
              <div className="kv">
                <span className="kv-key">評估候選</span>
                <span className="kv-val">{candidateSkill.name} v{candidateSkill.version}（trigger_word {candidateSkill.triggerWord}）</span>
              </div>
              <div className="kv">
                <span className="kv-key">留出集分數</span>
                <span className="kv-val">{candidateSkill.evalScore}（勝過基準 {candidateSkill.baselineScore}）</span>
              </div>
              <div className="kv">
                <span className="kv-key">評估清單</span>
                <span className="kv-val">風格／角色一致性、Ollie QA 通過率、已知失敗樣本（{candidateSkill.knownFailures.join('；')}）</span>
              </div>
            </div>
            <div className="list-divider" />
            <h3 className="section-title">A/B 人工盲審進度</h3>
            <Progress value={(blindReviewed / 20) * 100} tone={blindReviewed >= 20 ? 'ok' : 'warn'} label={`${blindReviewed} / 20 已盲審`} />
            <ActionRow>
              <button type="button" className="btn btn-sm" onClick={() => setBlindReviewed((n) => Math.min(20, n + 1))}>
                ▶ 下一組盲審（mock）
              </button>
              <button type="button" className="btn btn-sm" onClick={() => pushNotice('已執行留出集評估 POST /training/jobs/trj_201/eval：16 組提示，產生評估報告（mock）')}>
                執行留出集評估
              </button>
              <button type="button" className="btn btn-sm btn-primary" onClick={() => setTab('skills')}>
                前往 promote →
              </button>
            </ActionRow>
            <InfoNote tone={blindReviewed >= 20 ? 'ok' : 'warn'}>
              {blindReviewed >= 20 ? 'A/B 盲審完成，可進入 promote 人工確認。' : '盲審尚未完成：promote 按鈕會提示需先完成留出集評估與人工確認（不由訓練模型自評）。'}
            </InfoNote>
          </Panel>

          <Panel title="評估報告摘要（mock）" subtitle="以留出集＋Ollie QA 清單評估；風格／角色一致性與審核通過率須勝過基準。">
            <table className="table table-dense">
              <thead>
                <tr>
                  <th>指標</th>
                  <th>基準</th>
                  <th>候選</th>
                  <th>結果</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>Ollie QA 通過率</td>
                  <td className="mono">79.4%</td>
                  <td className="mono">88.2%</td>
                  <td><Badge tone="ok">勝過基準</Badge></td>
                </tr>
                <tr>
                  <td>角色一致性（人工盲審）</td>
                  <td className="mono">3.4 / 5</td>
                  <td className="mono">4.1 / 5</td>
                  <td><Badge tone="ok">勝過基準</Badge></td>
                </tr>
                <tr>
                  <td>3D 風格一致（3dsrx）</td>
                  <td className="mono">3.8 / 5</td>
                  <td className="mono">4.0 / 5</td>
                  <td><Badge tone="ok">勝過基準</Badge></td>
                </tr>
                <tr>
                  <td>已知失敗樣本</td>
                  <td className="mono">—</td>
                  <td>雨天場景偶爾多餘雨滴</td>
                  <td><Badge tone="warn">列入 model card</Badge></td>
                </tr>
              </tbody>
            </table>
            <InfoNote tone="info">
              Skill model card 必附：資料授權、dataset hash、config hash、LoRA checksum、已知失敗樣本、禁用場景、recommended_strength、compatible_engine_versions。
            </InfoNote>
          </Panel>
        </div>
      )}

      {tab === 'skills' && (
        <>
          <Panel
            title="Skill 版本與 promote（GET／POST /training/skills）"
            subtitle="semver、trigger_word 衝突檢查（如 3dsrx）、recommended_strength、compatible_engine_versions、known_failures；只有 promoted 版本才能被路由與提示詞引用。"
            padded={false}
          >
            <Table columns={skillColumns} rows={skills} rowKey={(s) => s.id} />
          </Panel>
          <div className="grid-2">
            <Panel title="promote 條件" subtitle="promote 需通過留出集評估與人工確認；資料僅來自核准素材。">
              <ul className="plain-list">
                <li>留出集分數勝過基準（目前候選 82.5% vs 74.0%，通過）。</li>
                <li>A/B 人工盲審完成（目前 {blindReviewed}/20）。</li>
                <li><span className="mono">trigger_word</span> 衝突檢查通過（3dsrx 已被使用，候選用 3dsrx_ollie）。</li>
                <li>tela 升版時，<span className="mono">compatible_engine_versions</span> 不符者自動標「待回歸」。</li>
                <li>promote 後可被模型路由與提示詞引用；<span className="mono">tela quantize --lora</span> 可烘焙進 INT4 檢查點。</li>
              </ul>
              <ActionRow>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={blindReviewed < 20}
                  onClick={() => {
                    if (blindReviewed < 20) {
                      pushNotice('promote 被阻擋：A/B 人工盲審尚未完成（需 20/20；mock 422）');
                      return;
                    }
                    setSkills((list) => list.map((x) => (x.id === candidateSkill.id ? { ...x, state: 'promoted' } : x)));
                    pushNotice(`已 promote ${candidateSkill.name} v${candidateSkill.version}（skill.promoted 事件；mock）`);
                  }}
                >
                  promote 候選版本（{candidateSkill.name} v{candidateSkill.version}）
                </button>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice('已下載 skill 匯出包（model card＋weights checksum＋config；mock）')}>
                  匯出 Skill
                </button>
                <button type="button" className="btn btn-sm" onClick={() => onNavigate('assets')}>
                  查看資產庫 LoRA →
                </button>
              </ActionRow>
              {blindReviewed < 20 && <InfoNote tone="warn">promote 被阻擋：A/B 人工盲審 {blindReviewed}/20 未完成，請先到「評估與 A/B」分頁完成盲審。</InfoNote>}
            </Panel>
            <Panel title="Skill 與引擎版本" subtitle="tela 0.5.20（abi v5）版本鎖定；Skill 升版先跑回歸。">
              <div className="kv-grid kv-single">
                <div className="kv">
                  <span className="kv-key">引擎目前版本</span>
                  <span className="kv-val mono">tela 0.5.20 · abi v5</span>
                </div>
                <div className="kv">
                  <span className="kv-key">相容 Skill</span>
                  <span className="kv-val">skill-ollie-style v0.3.0（候選）、ollie-firstframe-qwen v1.0.0（已 promote、已烘焙）</span>
                </div>
                <div className="kv">
                  <span className="kv-key">待回歸</span>
                  <span className="kv-val">尚無（升版時自動標記）</span>
                </div>
              </div>
            </Panel>
          </div>
        </>
      )}
    </div>
  );
}
