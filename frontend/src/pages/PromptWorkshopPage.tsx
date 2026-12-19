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
import { api, validatePromptText } from '../lib/api';
import { PROMPT_TASKS } from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { PromptSections, PromptTask } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { LivePromptWorkshopPage } from './live/LivePromptWorkshopPage';

type SectionKey = keyof PromptSections;

const SECTION_TABS: { id: SectionKey; label: string; hint: string }[] = [
  { id: 'integrated_multimodal_description', label: 'integrated_multimodal_description', hint: '畫面、動作、鏡頭與台詞（含 3dsrx 觸發詞、台詞逐字引用、時間軸到 12.25 秒）' },
  { id: 'overall_soundscape', label: 'overall_soundscape', hint: '環境音與對白清晰度（海浪、海鷗、腳步聲⋯）' },
  { id: 'non_diegetic_music', label: 'non_diegetic_music', hint: '非敘事配樂：風格、BPM、必須寫明 low volume under the dialogue' },
];

function composePrompt(sections: PromptSections): string {
  return SECTION_TABS.map((s) => `${s.id}:\n${sections[s.id]}`).join('\n\n');
}

function fmtCountdown(sec: number | null): string {
  if (sec === null) return '—';
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

const STATUS_LABEL: Record<PromptTask['status'], string> = {
  open: '待領取 open',
  leased: '已領取 leased',
  submitted: '已提交',
  rejected: '422 退回 rejected',
  ready: '校驗通過 ready',
};

export function PromptWorkshopPage(props: PageProps) {
  return api.mode === 'live' ? <LivePromptWorkshopPage {...props} /> : <MockPromptWorkshopPage {...props} />;
}

function MockPromptWorkshopPage({ onNavigate }: PageProps) {
  const [tasks, setTasks] = useState<PromptTask[]>(PROMPT_TASKS.map((t) => ({ ...t })));
  const [selectedId, setSelectedId] = useState(PROMPT_TASKS[0].id);
  const [section, setSection] = useState<SectionKey>('integrated_multimodal_description');
  const [drafts, setDrafts] = useState<Record<string, PromptSections>>({});
  const [problemsByTask, setProblemsByTask] = useState<Record<string, string[]>>(
    Object.fromEntries(PROMPT_TASKS.map((t) => [t.id, t.problems])),
  );
  const [notice, pushNotice] = useNotice();

  const selected = tasks.find((t) => t.id === selectedId) ?? tasks[0];
  const sections: PromptSections = drafts[selected.id] ?? selected.sections;
  const problems = problemsByTask[selected.id] ?? [];
  const combined = composePrompt(sections);

  const expectedTokens = selected.shotId === 'EP07-03'
    ? ['"Yellow, yellow, yellow!"', '"Yellow like the sun!"']
    : selected.shotId === 'EP07-04'
      ? ['"What color is it?"', '"It\'s blue!"']
      : ['"Blue, blue, blue!"', '"Blue like the sea!"'];

  const checks = [
    { label: `三段式欄位齊全（integrated_multimodal_description／overall_soundscape／non_diegetic_music）`, ok: SECTION_TABS.every((s) => sections[s.id].trim().length > 0) },
    { label: `觸發詞 ${selected.triggerWord} 出現在 integrated_multimodal_description`, ok: sections.integrated_multimodal_description.includes(selected.triggerWord) },
    { label: '時間軸連續覆蓋 0 到 12.25 秒（不是 12 秒）', ok: sections.integrated_multimodal_description.includes('12.25') || sections.non_diegetic_music.includes('12.25') },
    { label: 'non_diegetic_music 寫明「low volume under the dialogue」', ok: sections.non_diegetic_music.toLowerCase().includes('low volume under the dialogue') },
    { label: '每句台詞逐字引用分鏡英文原文', ok: expectedTokens.every((t) => combined.includes(t)) },
  ];

  const updateSection = (key: SectionKey, value: string) => {
    setDrafts((prev) => ({
      ...prev,
      [selected.id]: { ...(prev[selected.id] ?? selected.sections), [key]: value },
    }));
  };

  const patchTask = (id: string, patch: Partial<PromptTask>) => {
    setTasks((list) => list.map((t) => (t.id === id ? { ...t, ...patch } : t)));
  };

  const claim = (task: PromptTask) => {
    const token = `lease_${Math.random().toString(16).slice(2, 6)}`;
    patchTask(task.id, { status: 'leased', leaseToken: token, leaseExpiresInSec: 300 });
    pushNotice(`已原子領單 ${task.id}：lease_token=${token}，expected_version=${task.expectedVersion}，300 秒到期（mock POST /prompt-tasks/${task.id}/claim）`);
  };

  const heartbeat = () => {
    if (!selected.leaseToken) return;
    patchTask(selected.id, { leaseExpiresInSec: 300 });
    pushNotice(`已續約 ${selected.id} lease（${selected.leaseToken}）→ 到期時間重設 05:00（mock POST /prompt-tasks/${selected.id}/heartbeat）`);
  };

  const submit = () => {
    const found = validatePromptText(combined, selected.triggerWord);
    setProblemsByTask((prev) => ({ ...prev, [selected.id]: found }));
    if (found.length > 0) {
      patchTask(selected.id, { status: 'rejected', problems: found });
      pushNotice(`422 rejected：${found.length} 個問題，未進入渲染（mock PUT /prompt-tasks/${selected.id}）`);
      return;
    }
    patchTask(selected.id, { status: 'ready', problems: [] });
    pushNotice(`200 { status: "ready", problems: [] }：${selected.id} 已提交（lease_token＋expected_version＋nonce／簽名已核驗）`);
  };

  const simulateConflict = () => {
    pushNotice(`409 { error: "stale_version_or_lease_expired" }：expected_version ${selected.expectedVersion} 與伺服器版本不符，請重新領取或載入最新版（mock）`);
  };

  const taskColumns: Column<PromptTask>[] = [
    { key: 'id', header: 'task_id', render: (t) => <span className="mono cell-strong">{t.id}</span> },
    {
      key: 'shot',
      header: '段落',
      render: (t) => (
        <div>
          <div className="mono">{t.shotId}</div>
          <div className="cell-sub">{t.characters.join('、')}</div>
        </div>
      ),
    },
    { key: 'mode', header: '模式', render: (t) => <Badge tone={t.mode === 'I2VA' ? 'info' : 'neutral'}>{t.mode}</Badge> },
    { key: 'status', header: '狀態', render: (t) => <StateBadge state={t.status} label={STATUS_LABEL[t.status]} /> },
    {
      key: 'lease',
      header: 'lease',
      render: (t) =>
        t.leaseToken ? (
          <div>
            <div className="mono small">{t.leaseToken}</div>
            <div className="cell-sub">剩 {fmtCountdown(t.leaseExpiresInSec)}</div>
          </div>
        ) : (
          <span className="muted">—</span>
        ),
    },
    { key: 'ver', header: 'v', render: (t) => <span className="mono">v{t.expectedVersion}</span> },
    {
      key: 'author',
      header: '作者 / 模型',
      render: (t) => (
        <div>
          <div className="small">{t.author}</div>
          <div className="cell-sub">{t.model}</div>
        </div>
      ),
    },
    {
      key: 'prob',
      header: '校驗',
      render: (t) => {
        const list = problemsByTask[t.id] ?? [];
        const errors = list.filter((p) => !p.startsWith('提示：')).length;
        return errors > 0 ? <Badge tone="danger">{errors} 錯誤</Badge> : <Badge tone="ok">0 錯誤</Badge>;
      },
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (t) =>
        t.status === 'open' ? (
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={(e) => {
              e.stopPropagation();
              claim(t);
            }}
          >
            領單
          </button>
        ) : null,
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={5}
        title="提示詞工坊"
        priorities={['P0-MVP']}
        subtitle="只接受由 h3-prompt-writing 技能寫出的提示詞：工單 lease／heartbeat／逾時釋放；提交時核驗 lease_token、expected_version、nonce 與簽名。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => pushNotice('已派發提示詞工單給模型路由 qwen4:35b-a3b（mock POST /prompt-tasks）')}>
              ＋ 派發工單
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已呼叫 prompt.rewrite：依退回原因改寫 EP07-05 提示詞（mock；qwen4:35b-a3b 本地）')}>
              退回原因驅動改寫
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('review')}>
              前往審核中心 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <div className="stat-grid stat-grid-4">
        <StatTile
          label="工單"
          value={`${tasks.length} 張`}
          hint={`lease 中 ${tasks.filter((t) => t.status === 'leased').length} · open ${tasks.filter((t) => t.status === 'open').length} · rejected ${tasks.filter((t) => t.status === 'rejected').length}`}
          tone="info"
          icon="⌘"
        />
        <StatTile
          label="目前 lease"
          value={selected.leaseToken ?? '無'}
          hint={selected.leaseToken ? `到期倒數 ${fmtCountdown(selected.leaseExpiresInSec)} · heartbeat 續約` : '開單後以 POST …/claim 原子領取'}
          tone={selected.leaseToken ? 'ok' : 'warn'}
          icon="⏱"
        />
        <StatTile label="expected_version" value={`v${selected.expectedVersion}`} hint="版本不符或 lease 過期回 409；不沿用舊通過結果" tone="warn" icon="⇅" />
        <StatTile
          label="來源憑證"
          value={selected.credential.source}
          hint={`skill_version ${selected.credential.skillVersion} · nonce ${selected.credential.nonce}`}
          tone="p0mvp"
          icon="⛨"
        />
      </div>

      <Panel title="工單清單（GET /prompt-tasks?status=open 只列單）" subtitle="點選一列載入編輯器；領單為原子操作並回傳 lease_token 與到期時間。" padded={false}>
        <Table
          columns={taskColumns}
          rows={tasks}
          rowKey={(t) => t.id}
          dense
          activeRowKey={selected.id}
          onRowClick={(t) => setSelectedId(t.id)}
        />
      </Panel>

      <div className="grid-2 grid-editor">
        <Panel
          title={`三段式提示詞編輯器 · ${selected.id}（${selected.shotId}）`}
          subtitle={`模式 ${selected.mode} · 觸發詞 ${selected.triggerWord} · 角色 ${selected.characters.join('、')}`}
          actions={
            <div className="inline-tags">
              <StateBadge state={selected.status} label={STATUS_LABEL[selected.status]} />
              <Badge tone="neutral">expected_version v{selected.expectedVersion}</Badge>
            </div>
          }
        >
          <div className="lease-bar">
            <div className="lease-info">
              <span className="health-key">lease</span>
              <span className="mono">{selected.leaseToken ?? '尚未領取'}</span>
              {selected.leaseToken ? (
                <Badge tone="info" dot>
                  到期倒數 {fmtCountdown(selected.leaseExpiresInSec)}
                </Badge>
              ) : (
                <Badge tone="warn">未領取</Badge>
              )}
            </div>
            <div className="inline-btns">
              {selected.leaseToken ? (
                <>
                  <button type="button" className="btn btn-sm" onClick={heartbeat}>
                    ♥ heartbeat 續約
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      patchTask(selected.id, { leaseToken: null, leaseExpiresInSec: null, status: 'open' });
                      pushNotice(`已釋放 ${selected.id} lease（mock；逾時亦會自動釋放，避免兩個 agent 領同一張）`);
                    }}
                  >
                    釋放 lease
                  </button>
                </>
              ) : (
                <button type="button" className="btn btn-sm btn-primary" onClick={() => claim(selected)}>
                  原子領單（claim）
                </button>
              )}
            </div>
          </div>

          <Tabs
            items={SECTION_TABS.map((s) => ({ id: s.id, label: s.label.replace('integrated_multimodal_description', '① 整合描述').replace('overall_soundscape', '② 整體聲音').replace('non_diegetic_music', '③ 非敘事配樂') }))}
            active={section}
            onChange={(id) => setSection(id as SectionKey)}
          />
          <div className="field-hint">{SECTION_TABS.find((s) => s.id === section)?.hint}</div>
          <textarea
            className="editor-area mono"
            rows={12}
            value={sections[section]}
            onChange={(e) => updateSection(section, e.target.value)}
            spellCheck={false}
            aria-label={`${section} 編輯區`}
          />
          <div className="field-code">{section}:</div>

          <div className="editor-checks">
            {checks.map((c) => (
              <div className={`check-line ${c.ok ? 'is-ok' : 'is-bad'}`} key={c.label}>
                <span className="check-icon" aria-hidden="true">
                  {c.ok ? '✓' : '✕'}
                </span>
                <span>{c.label}</span>
              </div>
            ))}
          </div>

          <div className="problems-box">
            <h3 className="section-title">
              結構校驗問題{' '}
              {problems.length > 0 ? <Badge tone="danger">{problems.filter((p) => !p.startsWith('提示：')).length} 錯誤</Badge> : <Badge tone="ok">0 錯誤</Badge>}
            </h3>
            {problems.length === 0 ? (
              <div className="cell-sub">目前沒有校驗問題。可提交（PUT）並等待 200 ready。</div>
            ) : (
              <ul className="problem-list">
                {problems.map((p) => (
                  <li key={p} className={p.startsWith('提示：') ? 'problem-hint' : 'problem-error'}>
                    {p.startsWith('提示：') ? 'ⓘ ' : '✕ '}
                    {p}
                  </li>
                ))}
              </ul>
            )}
          </div>

          <ActionRow>
            <button type="button" className="btn btn-primary" onClick={submit}>
              提交提示詞（PUT /prompt-tasks/{selected.id}）
            </button>
            <button type="button" className="btn" onClick={simulateConflict}>
              模擬 expected_version 衝突（409）
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => {
                setDrafts((prev) => {
                  const next = { ...prev };
                  delete next[selected.id];
                  return next;
                });
                setProblemsByTask((prev) => ({ ...prev, [selected.id]: selected.problems }));
                pushNotice(`已還原 ${selected.id} 編輯內容（mock）`);
              }}
            >
              還原
            </button>
            <button type="button" className="btn" onClick={() => pushNotice(`已標記退回重寫：${selected.id}（交大模型 prompt.rewrite，附退回原因標籤）`)}>
              退回重寫
            </button>
          </ActionRow>
          <InfoNote tone={problems.length > 0 ? 'warn' : 'ok'}>
            提交必帶：<span className="mono">lease_token</span>、<span className="mono">expected_version</span>、
            <span className="mono">Idempotency-Key</span> 與來源憑證（source／skill_version／nonce／signature）。同 key 同內容重送回原結果；同 key 不同內容或版本不符回 409。
          </InfoNote>
        </Panel>

        <div className="stack">
          <Panel title="來源憑證（source nonce 簽名）" subtitle="手改後不得沿用原來源標籤；每次提交記錄模型與完整修改歷程。">
            <div className="kv-grid kv-single">
              <div className="kv">
                <span className="kv-key">source</span>
                <span className="kv-val mono">{selected.credential.source}</span>
              </div>
              <div className="kv">
                <span className="kv-key">skill_version</span>
                <span className="kv-val mono">{selected.credential.skillVersion}</span>
              </div>
              <div className="kv">
                <span className="kv-key">nonce</span>
                <span className="kv-val mono">{selected.credential.nonce}</span>
              </div>
              <div className="kv">
                <span className="kv-key">signature</span>
                <span className="kv-val mono">{selected.credential.signature}</span>
              </div>
              <div className="kv">
                <span className="kv-key">提交者 / 模型</span>
                <span className="kv-val">{selected.author} · {selected.model}</span>
              </div>
              <div className="kv">
                <span className="kv-key">冪等鍵</span>
                <span className="kv-val mono">Idempotency-Key: idem-pt-{selected.id.replace('pt_', '')}</span>
              </div>
            </div>
            <InfoNote tone="warn">
              nonce 一次性；簽名驗證失敗或 skill_version 不符 → 422 rejected。手動修改後需重新走 h3-prompt-writing 重簽。
            </InfoNote>
          </Panel>

          <Panel title="版本與差異" subtitle={`共 ${selected.versions.length} 個版本；舊版永不覆蓋。`}>
            {selected.versions.length === 0 ? (
              <div className="cell-sub">此工單尚無提交版本。</div>
            ) : (
              <ol className="version-list">
                {selected.versions.map((v) => (
                  <li key={v.version} className={v.version === selected.expectedVersion ? 'is-current' : ''}>
                    <div className="version-head">
                      <span className="mono cell-strong">v{v.version}</span>
                      <span>{v.author}</span>
                      <span className="mono cell-sub">{v.at}</span>
                      {v.version === selected.expectedVersion && <Badge tone="warn">目前</Badge>}
                    </div>
                    <div className="cell-sub">{v.note}</div>
                  </li>
                ))}
              </ol>
            )}
            <div className="list-divider" />
            <h3 className="section-title">支援模式</h3>
            <div className="inline-tags">
              {(['I2VA', 'FL2VA', 'Ref2VA', 'T2VA'] as const).map((m) => (
                <Badge key={m} tone={m === selected.mode ? 'ok' : 'neutral'}>
                  {m}
                </Badge>
              ))}
            </div>
            <div className="cell-sub" style={{ marginTop: 8 }}>
              I2VA：首幀作 --ref start_frame.png；FL2VA：文生影片；Ref2VA：多參考角色替換；T2VA：純文字。
            </div>
          </Panel>
        </div>
      </div>
    </div>
  );
}
