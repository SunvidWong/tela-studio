import { useEffect, useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  PageHeader,
  Panel,
  StateBadge,
  StatTile,
  Table,
  Tabs,
  type Column,
} from '../../components/ui';
import { BackendPendingNote, ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { api, maskToken, newIdempotencyKey, validatePromptText } from '../../lib/api';
import type { ClaimResponse, PromptTaskOut } from '../../lib/backendTypes';
import { formatCountdown, formatEpochSeconds, parseCommaList, truncateText } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { getSelectedEpisodeId } from '../../lib/selection';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

const FIELDS = [
  'integrated_multimodal_description',
  'overall_soundscape',
  'non_diegetic_music',
] as const;

type Field = (typeof FIELDS)[number];
type Sections = Record<Field, string>;

const SECTION_HINT: Record<Field, string> = {
  integrated_multimodal_description: '畫面、動作、鏡頭與台詞（含 3dsrx 觸發詞、台詞逐字引用、時間軸到 12.25 秒）',
  overall_soundscape: '環境音與對白清晰度（海浪、海鷗、腳步聲⋯）',
  non_diegetic_music: '非敘事配樂：風格、BPM、必須寫明 low volume under the dialogue',
};

function composePrompt(sections: Sections): string {
  return FIELDS.map((field) => `${field}:\n${sections[field]}`).join('\n\n');
}

function templateSections(task: PromptTaskOut): Sections {
  const payload = task.payload ?? {};
  const beats = payload.beats ?? [];
  const seconds = typeof payload.seconds === 'number' ? payload.seconds : 12.25;
  const trigger = payload.rules?.trigger ?? '3dsrx';
  const fields = payload.rules?.fields ?? [...FIELDS];
  const characters = (payload.characters ?? []).join(', ') || 'characters';
  const mode = payload.mode ?? 'I2VA';
  const dialogue = beats
    .filter((beat) => beat.dialogue_en)
    .map(
      (beat) =>
        `${beat.start_frame}-${beat.end_frame} frames: ${beat.speaker ?? 'speaker'} says "${beat.dialogue_en}"`,
    )
    .join('\n');
  const musicRule = payload.rules?.music_instruction ?? 'low volume under the dialogue';
  return {
    integrated_multimodal_description:
      `${trigger}, 3D storybook style, consistent character cards (${characters}). ${mode} shot. ` +
      `Timeline continuously covers 0.00s to ${seconds.toFixed(2)}s (0-${payload.frame_count ?? 294} frames @ ${payload.fps ?? 24}fps).\n` +
      (dialogue || '[逐字引用分鏡英文台詞]') +
      `\nFields required: ${fields.join(', ')}.`,
    overall_soundscape:
      'Soft outdoor ambience, footsteps and light wind; dialogue is clear and forward in the mix.',
    non_diegetic_music:
      `Gentle storybook underscore at 96 BPM, ${musicRule}; fades out by ${seconds.toFixed(2)}s.`,
  };
}

function parseSections(prompt: string | null, task: PromptTaskOut): Sections {
  const fallback = templateSections(task);
  if (!prompt) return fallback;
  const found: { field: Field; markerStart: number; valueStart: number }[] = [];
  for (const field of FIELDS) {
    const marker = `${field}:`;
    const index = prompt.indexOf(marker);
    if (index >= 0) found.push({ field, markerStart: index, valueStart: index + marker.length });
  }
  if (found.length === 0) return { ...fallback, integrated_multimodal_description: prompt };
  found.sort((a, b) => a.markerStart - b.markerStart);
  const parsed: Sections = { ...fallback };
  found.forEach((item, idx) => {
    const end = idx + 1 < found.length ? found[idx + 1].markerStart : prompt.length;
    const value = prompt.slice(item.valueStart, end).trim();
    parsed[item.field] = value;
  });
  return parsed;
}

function triggerFor(task: PromptTaskOut | null): string {
  return task?.payload?.rules?.trigger ?? '3dsrx';
}

function deriveEpisodeId(shotId: string | undefined | null): string {
  if (!shotId) return '';
  return shotId.replace(/-\d+$/, '');
}

function skillVersionFor(task: PromptTaskOut | null): string {
  return task?.skill_version ?? task?.payload?.rules?.required_skill_version ?? '2026-11';
}

interface Outcome {
  taskId: string;
  kind: 'ready' | 'rejected' | 'conflict' | 'info' | 'error';
  title: string;
  message: string;
  problems: string[];
}

export function LivePromptWorkshopPage({ onNavigate }: PageProps) {
  const [statusFilter, setStatusFilter] = useState<'open' | 'claimed' | 'submitted'>('open');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<Record<string, Sections>>({});
  const [problemsByTask, setProblemsByTask] = useState<Record<string, string[]>>({});
  const [claims, setClaims] = useState<Record<string, ClaimResponse>>({});
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [activeField, setActiveField] = useState<Field>('integrated_multimodal_description');
  const [showCreate, setShowCreate] = useState(false);
  const [createEpisodeId, setCreateEpisodeId] = useState(() => getSelectedEpisodeId() ?? '');
  const [createType, setCreateType] = useState<'video' | 'first_frame'>('video');
  const [createShotIds, setCreateShotIds] = useState('');
  const [createScriptVersion, setCreateScriptVersion] = useState('');
  const [notice, pushNotice] = useNotice();

  const listRes = useLiveResource(() => api.listPromptTasks(statusFilter), [statusFilter]);
  const detailRes = useLiveResource(
    async () => {
      if (!selectedId) return null;
      const base = await api.getPromptTask(selectedId);
      const episodeId = base.episode_id || deriveEpisodeId(base.shot_id);
      if (!episodeId) return base;
      try {
        const episodeTasks = await api.listEpisodePromptTasks(episodeId);
        const found = episodeTasks.tasks.find((task) => task.id === selectedId);
        return found ? { ...base, ...found } : base;
      } catch {
        return base;
      }
    },
    [selectedId],
    Boolean(selectedId),
  );

  const claimAction = useAction();
  const heartbeatAction = useAction();
  const submitAction = useAction();
  const createAction = useAction();

  useEffect(() => {
    if (!listRes.data) return;
    if (listRes.data.length === 0) {
      setSelectedId(null);
      return;
    }
    if (!selectedId || !listRes.data.some((task) => task.id === selectedId)) {
      setSelectedId(listRes.data[0].id);
    }
  }, [listRes.data, selectedId]);

  useEffect(() => {
    setActiveField('integrated_multimodal_description');
  }, [selectedId]);

  const tasks = listRes.data ?? [];
  const selected =
    (detailRes.data && detailRes.data.id === selectedId ? detailRes.data : null) ??
    tasks.find((task) => task.id === selectedId) ??
    null;
  const draft = selected ? drafts[selected.id] ?? parseSections(selected.prompt, selected) : null;
  const claim = selected ? claims[selected.id] ?? null : null;
  const selectedProblems = selected ? problemsByTask[selected.id] ?? [] : [];
  const combined = draft ? composePrompt(draft) : '';
  const triggerWord = triggerFor(selected);
  const musicInstruction = selected?.payload?.rules?.music_instruction ?? 'low volume under the dialogue';
  const expectedLines = (selected?.payload?.beats ?? [])
    .filter((beat) => Boolean(beat.dialogue_en))
    .map((beat) => beat.dialogue_en);
  const localChecks = draft
    ? [
        {
          label: '三段式欄位齊全（integrated_multimodal_description／overall_soundscape／non_diegetic_music）',
          ok: FIELDS.every((field) => draft[field].trim().length > 0),
        },
        {
          label: `觸發詞 ${triggerWord} 出現在 integrated_multimodal_description`,
          ok: draft.integrated_multimodal_description.includes(triggerWord),
        },
        {
          label: '時間軸連續覆蓋 0 到 12.25 秒（不是 12 秒）',
          ok: combined.includes('12.25'),
        },
        {
          label:
            musicInstruction === 'no music'
              ? 'non_diegetic_music 寫明「no music」（native_music_off）'
              : 'non_diegetic_music 寫明「low volume under the dialogue」',
          ok:
            musicInstruction === 'no music'
              ? draft.non_diegetic_music.toLowerCase().includes('no music')
              : draft.non_diegetic_music.toLowerCase().includes('low volume under the dialogue'),
        },
        {
          label: `每句台詞逐字引用分鏡英文原文（${expectedLines.length} 句）`,
          ok: expectedLines.every((line) => combined.includes(line)),
        },
      ]
    : [];

  const updateField = (field: Field, value: string) => {
    if (!selected) return;
    setDrafts((prev) => ({
      ...prev,
      [selected.id]: { ...(prev[selected.id] ?? parseSections(selected.prompt, selected)), [field]: value },
    }));
  };

  const selectTask = (task: PromptTaskOut) => {
    setSelectedId(task.id);
    setOutcome(null);
  };

  const claimTask = async (task: PromptTaskOut) => {
    const result = await claimAction.run(() => api.claimPromptTask(task.id));
    if (result) {
      setClaims((prev) => ({ ...prev, [task.id]: result }));
      pushNotice(`已原子領單 ${task.id}：expected_version v${result.expected_version}，lease 到期 ${formatEpochSeconds(result.expires_at)}`);
      setOutcome({
        taskId: task.id,
        kind: 'info',
        title: '200 已領單',
        message: `lease_token=${maskToken(result.lease_token)}；到期 ${formatEpochSeconds(result.expires_at)}；nonce／signature 已取得。`,
        problems: [],
      });
      listRes.reload();
      detailRes.reload();
    }
  };

  const heartbeat = async () => {
    if (!selected || !claim) return;
    const result = await heartbeatAction.run(() => api.heartbeatPromptTask(selected.id, claim.lease_token));
    if (result) {
      setClaims((prev) => ({
        ...prev,
        [selected.id]: { ...claim, lease_token: result.lease_token, expires_at: result.expires_at },
      }));
      pushNotice(`已續約 ${selected.id} lease 至 ${formatEpochSeconds(result.expires_at)}`);
      detailRes.reload();
    }
  };

  const submitTask = async () => {
    if (!selected || !draft) return;
    if (!claim) {
      setOutcome({
        taskId: selected.id,
        kind: 'error',
        title: '尚未領單',
        message: '請先按「原子領單（claim）」取得 lease_token、expected_version、nonce 與 signature，再提交提示詞。',
        problems: [],
      });
      pushNotice('尚未領單：PUT /prompt-tasks/{id} 需要有效的 lease_token 與來源憑證');
      return;
    }
    const problems = validatePromptText(combined, triggerWord, { musicInstruction });
    setProblemsByTask((prev) => ({ ...prev, [selected.id]: problems }));
    if (problems.length > 0) {
      setOutcome({
        taskId: selected.id,
        kind: 'rejected',
        title: `422 rejected（本地校驗 ${problems.length} 項）`,
        message: '未送出 PUT：請先修正提示詞結構問題。',
        problems,
      });
      pushNotice(`422 rejected：${problems.length} 個問題`);
      return;
    }
    const result = await submitAction.run(() =>
      api.submitPrompt(selected.id, {
        leaseToken: claim.lease_token,
        expectedVersion: claim.expected_version,
        idempotencyKey: newIdempotencyKey(),
        source: 'h3-prompt-writing',
        skillVersion: skillVersionFor(selected),
        nonce: claim.nonce,
        signature: claim.signature,
        prompt: combined,
        provider: 'web-ui',
        model: 'manual',
      }),
    );
    if (!result) return;
    if (result.status === 'ready') {
      setProblemsByTask((prev) => ({ ...prev, [selected.id]: [] }));
      setDrafts((prev) => {
        const next = { ...prev };
        delete next[selected.id];
        return next;
      });
      setClaims((prev) => {
        const next = { ...prev };
        delete next[selected.id];
        return next;
      });
      setOutcome({
        taskId: selected.id,
        kind: 'ready',
        title: '200 ready：已提交',
        message: `task ${result.task.id} 狀態 ${result.task.status}，expected_version v${result.task.expected_version}。`,
        problems: [],
      });
      pushNotice(`200 ready：${selected.id} 已提交（lease／nonce／簽名已核驗）`);
      setStatusFilter('submitted');
      listRes.reload();
      detailRes.reload();
    } else if (result.status === 'conflict') {
      setOutcome({
        taskId: selected.id,
        kind: 'conflict',
        title: `409 衝突（${result.error}）`,
        message: 'expected_version 或 lease 已失效；請重新載入／重新領單後再提交。',
        problems: [],
      });
      pushNotice(`409 ${result.error}：請重新領單或載入最新工單`);
      detailRes.reload();
    } else {
      setProblemsByTask((prev) => ({ ...prev, [selected.id]: result.problems }));
      setOutcome({
        taskId: selected.id,
        kind: 'rejected',
        title: `422 rejected${result.code ? `（${result.code}）` : ''}`,
        message: result.problems.length > 0 ? `${result.problems.length} 個問題` : '後端拒絕此提交',
        problems: result.problems,
      });
      pushNotice(`422 rejected：${result.problems.length} 個問題`);
    }
  };

  const createTasks = async () => {
    const ep = createEpisodeId.trim();
    if (!ep) {
      pushNotice('請輸入 episode_id');
      return;
    }
    const shotIds = parseCommaList(createShotIds);
    const body = {
      type: createType,
      ...(shotIds.length > 0 ? { shot_ids: shotIds } : {}),
      ...(createScriptVersion.trim() ? { expected_script_version: Number(createScriptVersion) } : {}),
    };
    const result = await createAction.run(() => api.createPromptTasks(ep, body));
    if (result) {
      pushNotice(`201 已派發 ${result.count} 張工單（episode ${result.episode_id}，script v${result.script_version}）`);
      setShowCreate(false);
      setCreateShotIds('');
      setStatusFilter('open');
      listRes.reload();
    }
  };

  const taskColumns: Column<PromptTaskOut>[] = [
    {
      key: 'id',
      header: 'task_id',
      render: (task) => (
        <div>
          <div className="mono cell-strong">{task.id}</div>
          <div className="cell-sub">
            {task.episode_id || deriveEpisodeId(task.shot_id)} · {task.shot_id}
          </div>
        </div>
      ),
    },
    { key: 'type', header: 'type', render: (task) => <Badge tone="neutral">{task.type}</Badge> },
    {
      key: 'status',
      header: '狀態',
      render: (task) => <StateBadge state={task.status === 'claimed' ? 'leased' : task.status} label={task.status} />,
    },
    {
      key: 'lease',
      header: 'lease',
      render: (task) => {
        const localClaim = claims[task.id];
        if (localClaim) {
          return (
            <div>
              <div className="mono small">{maskToken(localClaim.lease_token)}</div>
              <div className="cell-sub">剩 {formatCountdown(localClaim.expires_at)}</div>
            </div>
          );
        }
        return task.lease_expires_at ? (
          <span className="mono small">{formatEpochSeconds(task.lease_expires_at)}</span>
        ) : (
          <span className="muted">—</span>
        );
      },
    },
    { key: 'version', header: 'expected_version', render: (task) => <span className="mono">v{task.expected_version}</span> },
    {
      key: 'author',
      header: '作者 / 模型',
      render: (task) => (
        <div>
          <div className="small">{task.author_agent ?? '—'}</div>
          <div className="cell-sub">{task.model ?? '—'}</div>
        </div>
      ),
    },
    {
      key: 'prompt',
      header: 'prompt',
      render: (task) => <span className="cell-sub">{task.prompt ? '已提交' : '未提交'}</span>,
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (task) =>
        task.status === 'open' ? (
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={claimAction.pending}
            onClick={(event) => {
              event.stopPropagation();
              claimTask(task);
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
        title="提示詞工坊（Live）"
        subtitle="GET /prompt-tasks?status=、POST /{id}/claim（原子領單回 lease_token／expected_version／nonce／signature）、POST /{id}/heartbeat、PUT /{id}（必帶 Idempotency-Key）。"
        actions={
          <>
            <button type="button" className="btn" onClick={listRes.reload} disabled={listRes.loading}>
              {listRes.loading ? '載入中…' : '重新整理'}
            </button>
            <button type="button" className="btn btn-primary" onClick={() => setShowCreate((value) => !value)}>
              {showCreate ? '收合派發表單' : '＋ 派發工單'}
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('review')}>
              前往審核中心 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      {showCreate && (
        <Panel
          title="派發提示詞工單（POST /episodes/{ep}/prompt-tasks）"
          subtitle="需該集已有有效劇本版本；回 201（tasks 陣列）。409 script_missing／stale_version／task_exists、422 invalid_script 會顯示錯誤。"
        >
          <div className="live-form-grid">
            <label className="live-form-field">
              <span>episode_id</span>
              <input className="input" value={createEpisodeId} onChange={(e) => setCreateEpisodeId(e.target.value)} placeholder="EP07" />
            </label>
            <label className="live-form-field">
              <span>type</span>
              <select className="input" value={createType} onChange={(e) => setCreateType(e.target.value as 'video' | 'first_frame')}>
                <option value="video">video</option>
                <option value="first_frame">first_frame</option>
              </select>
            </label>
            <label className="live-form-field">
              <span>expected_script_version（選填）</span>
              <input className="input" type="number" value={createScriptVersion} onChange={(e) => setCreateScriptVersion(e.target.value)} />
            </label>
            <label className="live-form-field">
              <span>shot_ids（選填，逗號分隔；留空=全部）</span>
              <input className="input" value={createShotIds} onChange={(e) => setCreateShotIds(e.target.value)} placeholder="EP07-01, EP07-02" />
            </label>
          </div>
          <ActionRow>
            <button type="button" className="btn btn-primary" onClick={createTasks} disabled={createAction.pending}>
              {createAction.pending ? '派發中…' : '派發工單（POST）'}
            </button>
            <button type="button" className="btn" onClick={() => setShowCreate(false)}>
              取消
            </button>
          </ActionRow>
          {createAction.error && <ErrorBlock error={createAction.error} title="派發工單失敗" />}
        </Panel>
      )}

      {listRes.error && <ErrorBlock error={listRes.error} onRetry={listRes.reload} title="讀取提示詞工單失敗" />}
      {listRes.loading && !listRes.data && <LoadingBlock label="讀取提示詞工單中…" />}

      <Panel
        title="工單清單（GET /prompt-tasks?status=）"
        subtitle="只列單；點選一列載入明細與編輯器。領單為原子操作並回傳 lease_token 與到期時間。"
        padded={false}
        actions={
          <div className="chip-row">
            {(['open', 'claimed', 'submitted'] as const).map((status) => (
              <button
                key={status}
                type="button"
                className={`chip ${statusFilter === status ? 'is-active' : ''}`}
                onClick={() => {
                  setStatusFilter(status);
                  setSelectedId(null);
                  setOutcome(null);
                }}
              >
                {status}
              </button>
            ))}
          </div>
        }
      >
        {listRes.data && listRes.data.length === 0 ? (
          <EmptyState
            icon="⌘"
            title={`沒有 ${statusFilter} 狀態的工單`}
            description="可切換上方狀態，或用「派發工單」建立新工單（需先有劇本版本）。"
          />
        ) : (
          listRes.data && (
            <Table
              columns={taskColumns}
              rows={listRes.data}
              rowKey={(task) => task.id}
              dense
              activeRowKey={selectedId ?? undefined}
              onRowClick={selectTask}
            />
          )
        )}
        {claimAction.error && (
          <div className="panel-body">
            <ErrorBlock error={claimAction.error} title="領單失敗" />
          </div>
        )}
      </Panel>

      {selected && draft && (
        <>
          <div className="stat-grid stat-grid-4">
            <StatTile
              label="工單"
              value={selected.id}
              hint={`${selected.episode_id || deriveEpisodeId(selected.shot_id)} · ${selected.shot_id} · ${selected.type}`}
              tone="info"
              icon="⌘"
            />
            <StatTile
              label="lease"
              value={claim ? maskToken(claim.lease_token) : '未領取'}
              hint={claim ? `到期 ${formatEpochSeconds(claim.expires_at)}（剩 ${formatCountdown(claim.expires_at)}）` : '按「原子領單」取得 lease_token／nonce／signature'}
              tone={claim ? 'ok' : 'warn'}
              icon="⏱"
            />
            <StatTile
              label="expected_version"
              value={`v${claim?.expected_version ?? selected.expected_version}`}
              hint="版本不符或 lease 過期回 409；提交帶 Idempotency-Key"
              tone="warn"
              icon="⇅"
            />
            <StatTile
              label="來源憑證"
              value={selected.source ?? 'h3-prompt-writing'}
              hint={`skill_version ${skillVersionFor(selected)} · trigger ${triggerWord}`}
              tone="p0mvp"
              icon="⛨"
            />
          </div>

          {detailRes.error && <ErrorBlock error={detailRes.error} onRetry={detailRes.reload} title="讀取工單明細失敗" />}
          {detailRes.loading && !detailRes.data && <LoadingBlock label="讀取工單明細…" />}

          <div className="grid-2 grid-editor">
            <Panel
              title={`三段式提示詞編輯器 · ${selected.id}（${selected.shot_id}）`}
              subtitle={`模式 ${selected.payload?.mode ?? '—'} · 觸發詞 ${triggerWord} · 角色 ${(selected.payload?.characters ?? []).join('、') || '—'}`}
              actions={
                <div className="inline-tags">
                  <StateBadge state={selected.status === 'claimed' ? 'leased' : selected.status} label={selected.status} />
                  <Badge tone="neutral">expected_version v{claim?.expected_version ?? selected.expected_version}</Badge>
                </div>
              }
            >
              <div className="lease-bar">
                <div className="lease-info">
                  <span className="health-key">lease</span>
                  <span className="mono">{claim ? maskToken(claim.lease_token) : '尚未領取'}</span>
                  {claim ? (
                    <Badge tone="info" dot>
                      到期倒數 {formatCountdown(claim.expires_at)}
                    </Badge>
                  ) : (
                    <Badge tone="warn">未領取</Badge>
                  )}
                </div>
                <div className="inline-btns">
                  {claim ? (
                    <>
                      <button type="button" className="btn btn-sm" onClick={heartbeat} disabled={heartbeatAction.pending}>
                        {heartbeatAction.pending ? '續約中…' : '♥ heartbeat 續約'}
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          setClaims((prev) => {
                            const next = { ...prev };
                            delete next[selected.id];
                            return next;
                          });
                          pushNotice('已清除本頁 lease 狀態（後端 lease 仍會到期自動釋放；此分支未提供 release 端點）');
                        }}
                      >
                        清除本頁 lease
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      onClick={() => claimTask(selected)}
                      disabled={claimAction.pending}
                    >
                      {claimAction.pending ? '領單中…' : '原子領單（claim）'}
                    </button>
                  )}
                  <button type="button" className="btn btn-sm" onClick={detailRes.reload} disabled={detailRes.loading}>
                    重新載入
                  </button>
                </div>
              </div>
              {heartbeatAction.error && <ErrorBlock error={heartbeatAction.error} title="heartbeat 失敗" />}

              <Tabs
                items={FIELDS.map((field) => ({
                  id: field,
                  label: field
                    .replace('integrated_multimodal_description', '① 整合描述')
                    .replace('overall_soundscape', '② 整體聲音')
                    .replace('non_diegetic_music', '③ 非敘事配樂'),
                }))}
                active={activeField}
                onChange={(id) => setActiveField(id as Field)}
              />
              <div className="field-hint">{SECTION_HINT[activeField]}</div>
              <textarea
                className="editor-area mono"
                rows={12}
                value={draft[activeField]}
                onChange={(event) => updateField(activeField, event.target.value)}
                spellCheck={false}
                aria-label={`${activeField} 編輯區`}
              />
              <div className="field-code">{activeField}:</div>

              <div className="editor-checks">
                {localChecks.map((check) => (
                  <div className={`check-line ${check.ok ? 'is-ok' : 'is-bad'}`} key={check.label}>
                    <span className="check-icon" aria-hidden="true">
                      {check.ok ? '✓' : '✕'}
                    </span>
                    <span>{check.label}</span>
                  </div>
                ))}
              </div>

              <div className="problems-box">
                <h3 className="section-title">
                  結構校驗問題{' '}
                  {selectedProblems.length > 0 ? (
                    <Badge tone="danger">{selectedProblems.length} 錯誤</Badge>
                  ) : (
                    <Badge tone="ok">0 錯誤</Badge>
                  )}
                </h3>
                {selectedProblems.length === 0 ? (
                  <div className="cell-sub">目前沒有校驗問題。可提交（PUT）並等待 200 ready。</div>
                ) : (
                  <ul className="problem-list">
                    {selectedProblems.map((problem) => (
                      <li key={problem} className="problem-error">
                        ✕ {problem}
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              {outcome && outcome.taskId === selected.id && (
                <InfoNote
                  tone={
                    outcome.kind === 'ready' || outcome.kind === 'info'
                      ? 'ok'
                      : outcome.kind === 'rejected'
                        ? 'warn'
                        : 'danger'
                  }
                >
                  <strong>{outcome.title}</strong>
                  <div>{outcome.message}</div>
                  {outcome.problems.length > 0 && (
                    <ul className="problem-list">
                      {outcome.problems.map((problem) => (
                        <li key={problem} className="problem-error">
                          ✕ {problem}
                        </li>
                      ))}
                    </ul>
                  )}
                </InfoNote>
              )}
              {submitAction.error && <ErrorBlock error={submitAction.error} title="提交提示詞失敗" />}

              <ActionRow>
                <button type="button" className="btn btn-primary" onClick={submitTask} disabled={submitAction.pending}>
                  {submitAction.pending ? '提交中…' : `提交提示詞（PUT /prompt-tasks/${selected.id}）`}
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
                    setProblemsByTask((prev) => ({ ...prev, [selected.id]: [] }));
                    setOutcome(null);
                    pushNotice(`已還原 ${selected.id} 編輯內容`);
                  }}
                >
                  還原
                </button>
              </ActionRow>
              <InfoNote tone={selectedProblems.length > 0 ? 'warn' : 'ok'}>
                提交必帶：<span className="mono">lease_token</span>、<span className="mono">expected_version</span>、
                <span className="mono">Idempotency-Key</span> 與來源憑證（source／skill_version／nonce／signature）。同 key 同內容重送回原結果；同 key 不同內容或版本／lease 不符回 409。
              </InfoNote>
            </Panel>

            <div className="stack">
              <Panel title="來源憑證（source nonce 簽名）" subtitle="claim 會發一次性 nonce 與 signature；提交時核驗。">
                <div className="kv-grid kv-single">
                  <div className="kv">
                    <span className="kv-key">source</span>
                    <span className="kv-val mono">{selected.source ?? 'h3-prompt-writing'}</span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">skill_version</span>
                    <span className="kv-val mono">{skillVersionFor(selected)}</span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">nonce（claim）</span>
                    <span className="kv-val mono">{claim ? maskToken(claim.nonce) : selected.nonce ? maskToken(selected.nonce) : '—'}</span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">signature（claim）</span>
                    <span className="kv-val mono">
                      {claim ? maskToken(claim.signature) : selected.signature ? maskToken(selected.signature) : '—'}
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">目前 expected_version</span>
                    <span className="kv-val mono">v{claim?.expected_version ?? selected.expected_version}</span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">lease 到期</span>
                    <span className="kv-val mono">{formatEpochSeconds(claim?.expires_at ?? selected.lease_expires_at)}</span>
                  </div>
                </div>
                <InfoNote tone="warn">
                  nonce 一次性；簽名或來源憑證不符 → 422 invalid_provenance。手動修改後需重新領單或重簽；lease 過期或版本不符 → 409。
                </InfoNote>
              </Panel>

              <Panel title="工單 payload（Rules 與分鏡）" subtitle="後端建立工單時附的 work order；模板即依此產生。">
                <div className="kv-grid kv-single">
                  <div className="kv">
                    <span className="kv-key">mode / seconds</span>
                    <span className="kv-val mono">
                      {selected.payload?.mode ?? '—'} · {String(selected.payload?.seconds ?? '—')}s · {selected.payload?.frame_count ?? '—'} 幀 @ {selected.payload?.fps ?? '—'}fps
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">rules.required_source</span>
                    <span className="kv-val mono">{selected.payload?.rules?.required_source ?? '—'}</span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">rules.required_skill_version</span>
                    <span className="kv-val mono">{selected.payload?.rules?.required_skill_version ?? '—'}</span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">rules.trigger / fields</span>
                    <span className="kv-val mono">
                      {triggerWord} · {(selected.payload?.rules?.fields ?? []).join(', ') || '—'}
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">rules.music_instruction</span>
                    <span className="kv-val">{selected.payload?.rules?.music_instruction ?? '—'}</span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">beats / characters</span>
                    <span className="kv-val small">
                      {(selected.payload?.beats ?? []).length} 拍 · {(selected.payload?.characters ?? []).join('、') || '—'}
                    </span>
                  </div>
                  <div className="kv">
                    <span className="kv-key">validation</span>
                    <span className="kv-val small">{truncateText(JSON.stringify(selected.validation ?? {}), 120)}</span>
                  </div>
                </div>
              </Panel>

              <Panel title="提示詞工坊限制（後端待接）" subtitle="此分支未提供 release lease／rewrite 端點。">
                <BackendPendingNote>
                  手動釋放 lease（release）與 prompt.rewrite 自動改寫：後端尚無對應路由；lease 依 expires_at 自動釋放，提交失敗請重新領單。
                </BackendPendingNote>
              </Panel>
            </div>
          </div>
        </>
      )}

      {!selected && !listRes.loading && !listRes.error && listRes.data && (
        <EmptyState icon="⌘" title="尚未選擇工單" description="請先選擇或派發提示詞工單。" />
      )}
    </div>
  );
}
