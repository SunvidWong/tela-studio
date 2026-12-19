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
import { ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { api, describeApiError } from '../../lib/api';
import type {
  BeatOut,
  DiffResponseOut,
  ScriptVersionSummaryOut,
  StoryboardIn,
  ValidationResultOut,
} from '../../lib/backendTypes';
import { formatTimestamp, parseCommaList, parseLines } from '../../lib/format';
import type { PageProps } from '../../lib/nav';
import { getSelectedEpisodeId, setSelectedEpisodeId } from '../../lib/selection';
import { useAction, useLiveResource } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

type TabId = 'beats' | 'editor' | 'rules' | 'versions';

interface FlatBeat {
  shotId: string;
  beat: BeatOut;
  index: number;
}

function parseScriptInput(text: string): { ok: true; script: StoryboardIn } | { ok: false; message: string } {
  try {
    const parsed: unknown = JSON.parse(text);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { ok: false, message: '劇本 JSON 必須是物件（含 target_sentences 與 segments）' };
    }
    const candidate = parsed as Partial<StoryboardIn>;
    if (!Array.isArray(candidate.segments)) {
      return { ok: false, message: '劇本 JSON 缺少 segments 陣列' };
    }
    if (!Array.isArray(candidate.target_sentences)) {
      return { ok: false, message: '劇本 JSON 缺少 target_sentences 陣列' };
    }
    return { ok: true, script: candidate as StoryboardIn };
  } catch (err) {
    return { ok: false, message: `JSON 解析失敗：${err instanceof Error ? err.message : String(err)}` };
  }
}

export function LiveScriptStoryboardPage({ onNavigate }: PageProps) {
  const [episodeId, setEpisodeIdState] = useState<string | null>(() => getSelectedEpisodeId());
  const [episodeInput, setEpisodeInput] = useState(() => getSelectedEpisodeId() ?? '');
  const [tab, setTab] = useState<TabId>('beats');
  const [scriptText, setScriptText] = useState('');
  const [dirty, setDirty] = useState(false);
  const [localProblems, setLocalProblems] = useState<string[]>([]);
  const [validation, setValidation] = useState<ValidationResultOut | null>(null);
  const [diff, setDiff] = useState<DiffResponseOut | null>(null);
  const [outline, setOutline] = useState('');
  const [genTargets, setGenTargets] = useState('');
  const [genCharacters, setGenCharacters] = useState('');
  const [genScenes, setGenScenes] = useState('');
  const [notice, pushNotice] = useNotice();

  const episodeRes = useLiveResource(
    () => (episodeId ? api.getEpisode(episodeId) : Promise.resolve(null)),
    [episodeId],
    Boolean(episodeId),
  );
  const scriptRes = useLiveResource(
    () => (episodeId ? api.getScript(episodeId) : Promise.resolve(null)),
    [episodeId],
    Boolean(episodeId),
  );
  const versionsRes = useLiveResource(
    () => (episodeId ? api.listScriptVersions(episodeId) : Promise.resolve([])),
    [episodeId],
    Boolean(episodeId),
  );

  const validateAction = useAction();
  const saveAction = useAction();
  const generateAction = useAction();
  const diffAction = useAction();

  useEffect(() => {
    setDirty(false);
    setScriptText('');
    setValidation(null);
    setDiff(null);
    setLocalProblems([]);
    setOutline('');
    setGenTargets('');
  }, [episodeId]);

  useEffect(() => {
    if (scriptRes.data && !dirty) {
      setScriptText(JSON.stringify(scriptRes.data.script, null, 2));
      if (scriptRes.data.validation) setValidation(scriptRes.data.validation);
    }
  }, [scriptRes.data, dirty]);

  useEffect(() => {
    if (episodeRes.data && !genTargets) {
      setGenTargets(episodeRes.data.target_sentences.join('\n'));
      setGenCharacters(episodeRes.data.shots[0]?.characters.join(', ') ?? '');
    }
  }, [episodeRes.data, genTargets]);

  const reloadAll = () => {
    episodeRes.reload();
    scriptRes.reload();
    versionsRes.reload();
  };

  const applyEpisode = () => {
    const id = episodeInput.trim();
    if (!id) {
      pushNotice('請輸入 episode_id');
      return;
    }
    setSelectedEpisodeId(id);
    setEpisodeIdState(id);
  };

  const runValidate = async () => {
    if (!episodeId) return;
    setLocalProblems([]);
    const parsed = parseScriptInput(scriptText);
    if (!parsed.ok) {
      setLocalProblems([parsed.message]);
      pushNotice('劇本 JSON 格式錯誤，未送出校驗');
      return;
    }
    const result = await validateAction.run(() => api.validateScript(episodeId, { script: parsed.script }));
    if (result) {
      setValidation(result);
      pushNotice(`校驗完成：${result.valid ? '通過' : `${result.error_count} 錯誤／${result.warning_count} 警告`}`);
    }
  };

  const saveDraft = async () => {
    if (!episodeId || !scriptRes.data) return;
    setLocalProblems([]);
    const parsed = parseScriptInput(scriptText);
    if (!parsed.ok) {
      setLocalProblems([parsed.message]);
      pushNotice('劇本 JSON 格式錯誤，未送出儲存');
      return;
    }
    const expectedVersion = scriptRes.data.version;
    const saved = await saveAction.run(() =>
      api.putScript(episodeId, {
        expected_version: expectedVersion,
        source: 'manual',
        script: parsed.script,
      }),
    );
    if (saved) {
      pushNotice(`已儲存劇本 v${saved.version}（source=${saved.source}）`);
      setDirty(false);
      if (saved.validation) setValidation(saved.validation);
      reloadAll();
    }
  };

  const generate = async () => {
    if (!episodeId || !scriptRes.data) return;
    const targets = parseLines(genTargets);
    if (targets.length === 0) {
      pushNotice('script.generate 需要至少一句 target_sentences');
      return;
    }
    const expectedVersion = scriptRes.data.version;
    const result = await generateAction.run(() =>
      api.generateScript(episodeId, {
        expected_version: expectedVersion,
        outline: outline.trim(),
        target_sentences: targets,
        characters: parseCommaList(genCharacters).length > 0 ? parseCommaList(genCharacters) : null,
        scenes: parseCommaList(genScenes),
      }),
    );
    if (result) {
      pushNotice(`模型生成成功：v${result.version}（${result.generator ?? 'generator'}，attempts ${result.attempts.length}）`);
      setDirty(false);
      if (result.validation) setValidation(result.validation);
      reloadAll();
    }
  };

  const loadDiff = async () => {
    if (!episodeId || !versionsRes.data || versionsRes.data.length < 2) {
      pushNotice('需要至少兩個劇本版本才能 diff');
      return;
    }
    const sorted = [...versionsRes.data].sort((a, b) => b.version - a.version);
    const result = await diffAction.run(() => api.diffScript(episodeId, sorted[1].version, sorted[0].version));
    if (result) {
      setDiff(result);
      pushNotice(`已取得 v${result.from_version} → v${result.to_version} diff（${result.changes.length} 項）`);
    }
  };

  const script = scriptRes.data?.script ?? null;
  const flatBeats: FlatBeat[] = script
    ? script.segments.flatMap((segment) =>
        segment.beats.map((beat) => ({ shotId: segment.shot_id, beat, index: beat.order })),
      )
    : [];
  const currentValidation = validation ?? scriptRes.data?.validation ?? null;
  const failCount = currentValidation?.problems.filter((problem) => problem.severity === 'error').length ?? 0;

  const beatColumns: Column<FlatBeat>[] = [
    {
      key: 'shot',
      header: '段／拍',
      render: (row) => (
        <div>
          <div className="mono cell-strong">{row.shotId}</div>
          <div className="cell-sub">第 {row.index} 拍</div>
        </div>
      ),
    },
    {
      key: 'frames',
      header: '起訖幀',
      render: (row) => (
        <span className="mono">
          {row.beat.start_frame} → {row.beat.end_frame}
        </span>
      ),
    },
    {
      key: 'chars',
      header: '在場角色',
      render: (row) => (
        <div className="inline-tags">
          {row.beat.characters.length === 0 ? <span className="muted">—</span> : row.beat.characters.map((c) => <Badge key={c} tone="neutral">{c}</Badge>)}
        </div>
      ),
    },
    { key: 'action', header: '繁中動作／鏡位', render: (row) => <span>{row.beat.action_camera_zh || '—'}</span> },
    {
      key: 'dialogue',
      header: '英文台詞原文',
      render: (row) => (
        <div>
          <div className="dialogue-en">“{row.beat.dialogue_en || '—'}”</div>
          <div className="cell-sub">說話者：{row.beat.speaker ?? '—'}</div>
        </div>
      ),
    },
    { key: 'gloss', header: '繁中釋義', render: (row) => <span className="muted-zh">{row.beat.translation_zh || '—'}</span> },
  ];

  const versionColumns: Column<ScriptVersionSummaryOut>[] = [
    { key: 'v', header: '版本', render: (v) => <span className="mono cell-strong">v{v.version}</span> },
    { key: 'source', header: '來源', render: (v) => <Badge tone="neutral">{v.source}</Badge> },
    { key: 'valid', header: '校驗', render: (v) => <StateBadge state={v.valid ? 'pass' : 'fail'} label={v.valid ? 'valid' : 'invalid'} /> },
    { key: 'segments', header: '段數', render: (v) => <span className="mono">{v.segment_count}</span> },
    {
      key: 'generator',
      header: 'generator / model',
      render: (v) => (
        <span className="mono small">
          {v.generator ?? '—'} · {v.model ?? '—'}
        </span>
      ),
    },
    { key: 'author', header: '作者', render: (v) => <span className="small">{v.author_agent ?? '—'}</span> },
    { key: 'at', header: '時間', render: (v) => <span className="mono small">{formatTimestamp(v.created_at)}</span> },
  ];

  return (
    <div className="page">
      <PageHeader
        index={3}
        title="劇本與分鏡（Live）"
        subtitle="GET／PUT /episodes/{ep}/script、POST script:validate、POST script:generate、版本列表與 diff。"
        actions={
          <>
            <input
              className="input live-inline-input"
              value={episodeInput}
              onChange={(e) => setEpisodeInput(e.target.value)}
              placeholder="episode_id（例如 EP07）"
              aria-label="episode id"
            />
            <button type="button" className="btn" onClick={applyEpisode}>
              載入集數
            </button>
            <button type="button" className="btn" onClick={reloadAll} disabled={!episodeId || scriptRes.loading}>
              {scriptRes.loading ? '載入中…' : '重新整理'}
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('prompts')}>
              提示詞工坊 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      {!episodeId && (
        <EmptyState
          icon="✎"
          title="尚未選擇集數"
          description="請先在「系列」頁選擇集數，或直接在上方輸入 episode_id 後載入。"
          action={
            <button type="button" className="btn btn-primary" onClick={() => onNavigate('series')}>
              前往系列頁 →
            </button>
          }
        />
      )}

      {episodeId && episodeRes.error && (
        <ErrorBlock error={episodeRes.error} onRetry={episodeRes.reload} title="讀取集數失敗" />
      )}
      {episodeId && scriptRes.error && (
        <ErrorBlock error={scriptRes.error} onRetry={scriptRes.reload} title="讀取劇本失敗" />
      )}
      {episodeId && scriptRes.loading && !scriptRes.data && <LoadingBlock label="讀取劇本與分鏡中…" />}

      {episodeId && scriptRes.data && (
        <>
          <div className="stat-grid stat-grid-4">
            <StatTile
              label="集數"
              value={episodeRes.data?.id ?? episodeId}
              hint={`${episodeRes.data?.title ?? '—'} · status ${episodeRes.data?.status ?? '—'}`}
              tone="info"
              icon="▦"
            />
            <StatTile
              label="劇本版本"
              value={`v${scriptRes.data.version}`}
              hint={`source ${scriptRes.data.source} · ${scriptRes.data.script.segments.length} 段 / ${flatBeats.length} 拍`}
              tone="p0mvp"
              icon="#"
            />
            <StatTile
              label="規則校驗"
              value={currentValidation ? (currentValidation.valid ? '通過' : `${failCount} 錯誤`) : '未校驗'}
              hint={
                currentValidation
                  ? `${currentValidation.error_count} 錯誤 / ${currentValidation.warning_count} 警告 · 規則集 ${currentValidation.rule_set_version}`
                  : '按「規則校驗」呼叫 script:validate'
              }
              tone={currentValidation ? (currentValidation.valid ? 'ok' : 'warn') : 'neutral'}
              icon="✓"
            />
            <StatTile
              label="目標句"
              value={scriptRes.data.script.target_sentences.length}
              hint={scriptRes.data.script.target_sentences.slice(0, 2).join('／') || '—'}
              tone="ok"
              icon="★"
            />
          </div>

          <Tabs
            items={[
              { id: 'beats', label: '分鏡表（段 × 拍）', count: flatBeats.length },
              { id: 'editor', label: '劇本編輯／生成' },
              { id: 'rules', label: '規則校驗', count: currentValidation ? currentValidation.problems.length : 0 },
              { id: 'versions', label: '版本與 diff', count: versionsRes.data?.length ?? 0 },
            ]}
            active={tab}
            onChange={(id) => setTab(id as TabId)}
          />

          {tab === 'beats' && (
            <Panel
              title={`分鏡表 · ${episodeId}（v${scriptRes.data.version}）`}
              subtitle="每拍記錄起訖幀、在場角色、繁中動作與鏡位、英文台詞原文與說話者、繁中釋義。"
              padded={false}
            >
              {flatBeats.length === 0 ? (
                <EmptyState
                  icon="✎"
                  title="尚無分鏡內容"
                  description="可在「劇本編輯／生成」分頁用模型生成或直接寫入 JSON。"
                />
              ) : (
                <Table columns={beatColumns} rows={flatBeats} rowKey={(row) => `${row.shotId}-${row.index}`} dense />
              )}
            </Panel>
          )}

          {tab === 'editor' && (
            <div className="grid-2 grid-aside">
              <Panel
                title={`劇本 JSON 編輯器（PUT /episodes/${episodeId}/script）`}
                subtitle={`expected_version=${scriptRes.data.version}（v0 skeleton 可用 expected_version=0 首次寫入）`}
                actions={
                  <div className="inline-tags">
                    <Badge tone="warn">expected_version v{scriptRes.data.version}</Badge>
                    {dirty && <Badge tone="info">未儲存</Badge>}
                  </div>
                }
              >
                <textarea
                  className="editor-area mono"
                  rows={20}
                  value={scriptText}
                  onChange={(e) => {
                    setScriptText(e.target.value);
                    setDirty(true);
                  }}
                  spellCheck={false}
                  aria-label="劇本 JSON 編輯器"
                />
                <ActionRow>
                  <button type="button" className="btn" onClick={runValidate} disabled={validateAction.pending}>
                    {validateAction.pending ? '校驗中…' : '校驗（script:validate）'}
                  </button>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      setScriptText(JSON.stringify(scriptRes.data?.script ?? {}, null, 2));
                      setDirty(false);
                      setLocalProblems([]);
                    }}
                  >
                    還原為目前版本
                  </button>
                  <button type="button" className="btn btn-primary" onClick={saveDraft} disabled={saveAction.pending || !dirty}>
                    {saveAction.pending ? '儲存中…' : '儲存草稿（PUT）'}
                  </button>
                </ActionRow>
                {localProblems.length > 0 && (
                  <InfoNote tone="danger">
                    {localProblems.map((p) => (
                      <div key={p}>✕ {p}</div>
                    ))}
                  </InfoNote>
                )}
                {validateAction.error && <ErrorBlock error={validateAction.error} title="校驗失敗" />}
                {saveAction.error && <ErrorBlock error={saveAction.error} title="儲存劇本失敗" />}
                {currentValidation && (
                  <InfoNote tone={currentValidation.valid ? 'ok' : 'warn'}>
                    校驗結果：{currentValidation.error_count} 錯誤 / {currentValidation.warning_count} 警告（規則集 {currentValidation.rule_set_version}，{currentValidation.frame_count} 幀 @ {currentValidation.fps}fps = {currentValidation.duration_seconds}s）
                  </InfoNote>
                )}
              </Panel>

              <div className="stack">
                <Panel
                  title="模型生成（POST script:generate）"
                  subtitle="送出 outline／target_sentences／characters／scenes；後端帶入規則校驗重試（最多 2 次）。"
                >
                  <div className="live-form-grid live-form-single">
                    <label className="live-form-field">
                      <span>outline</span>
                      <textarea className="editor-area" rows={3} value={outline} onChange={(e) => setOutline(e.target.value)} placeholder="EP07 Colors All Around：Ollie 與朋友找顏色…" />
                    </label>
                    <label className="live-form-field">
                      <span>target_sentences（每行一句，至少 1 句）</span>
                      <textarea className="editor-area mono" rows={4} value={genTargets} onChange={(e) => setGenTargets(e.target.value)} />
                    </label>
                    <label className="live-form-field">
                      <span>characters（逗號分隔，留空用系列預設）</span>
                      <input className="input" value={genCharacters} onChange={(e) => setGenCharacters(e.target.value)} placeholder="ollie, pinch" />
                    </label>
                    <label className="live-form-field">
                      <span>scenes（逗號分隔）</span>
                      <input className="input" value={genScenes} onChange={(e) => setGenScenes(e.target.value)} placeholder="garden" />
                    </label>
                  </div>
                  <ActionRow>
                    <button type="button" className="btn btn-primary" onClick={generate} disabled={generateAction.pending}>
                      {generateAction.pending ? '生成中…' : '模型生成（script.generate）'}
                    </button>
                    <button type="button" className="btn" onClick={reloadAll} disabled={scriptRes.loading}>
                      重新載入
                    </button>
                  </ActionRow>
                  {generateAction.error && (
                    <>
                      <ErrorBlock error={generateAction.error} title="模型生成失敗" />
                      {describeApiError(generateAction.error).problems.length === 0 && (
                        <InfoNote tone="warn">{describeApiError(generateAction.error).hint}</InfoNote>
                      )}
                    </>
                  )}
                </Panel>

                <Panel title="來源與版本策略" subtitle="人寫／模型生成／匯入三種來源；每次寫入建立新版本，舊版永不覆蓋。">
                  <div className="kv-grid kv-single">
                    <div className="kv">
                      <span className="kv-key">目前版本</span>
                      <span className="kv-val mono">
                        v{scriptRes.data.version} · source {scriptRes.data.source}
                      </span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">generator / model</span>
                      <span className="kv-val mono">
                        {scriptRes.data.generator ?? '—'} · {scriptRes.data.model ?? '—'}
                      </span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">最後更新</span>
                      <span className="kv-val mono">{formatTimestamp(scriptRes.data.created_at)}</span>
                    </div>
                  </div>
                  <InfoNote tone="warn">
                    版本衝突（expected_version 不符）回 409 stale_version；請重新載入最新版本後再編輯。
                  </InfoNote>
                </Panel>
              </div>
            </div>
          )}

          {tab === 'rules' && (
            <Panel
              title={`規則校驗結果（POST /episodes/${episodeId}/script:validate）`}
              subtitle="可配置規則集；問題分 error／warning 並附 path。"
              padded={false}
              actions={
                <button type="button" className="btn btn-sm" onClick={runValidate} disabled={validateAction.pending}>
                  {validateAction.pending ? '校驗中…' : '重新校驗'}
                </button>
              }
            >
              {!currentValidation ? (
                <EmptyState icon="✓" title="尚未校驗" description="按「重新校驗」呼叫 script:validate。" />
              ) : (
                <>
                  <div className="panel-body">
                    <div className="inline-tags">
                      <Badge tone={currentValidation.valid ? 'ok' : 'danger'}>
                        {currentValidation.valid ? 'valid' : 'invalid'}
                      </Badge>
                      <Badge tone="neutral">error {currentValidation.error_count}</Badge>
                      <Badge tone="warn">warning {currentValidation.warning_count}</Badge>
                      <Badge tone="neutral">rule_set {currentValidation.rule_set_version}</Badge>
                    </div>
                  </div>
                  {currentValidation.problems.length === 0 ? (
                    <EmptyState icon="✓" title="沒有校驗問題" description="可確認定稿並派發提示詞工單。" />
                  ) : (
                    <table className="table table-dense">
                      <thead>
                        <tr>
                          <th>嚴重度</th>
                          <th>code</th>
                          <th>path</th>
                          <th>訊息</th>
                        </tr>
                      </thead>
                      <tbody>
                        {currentValidation.problems.map((problem, index) => (
                          <tr key={`${problem.code}-${problem.path}-${index}`}>
                            <td>
                              <StateBadge state={problem.severity === 'error' ? 'fail' : 'warn'} label={problem.severity} />
                            </td>
                            <td className="mono small">{problem.code}</td>
                            <td className="mono small">{problem.path}</td>
                            <td>{problem.message}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </>
              )}
              {validateAction.error && (
                <div className="panel-body">
                  <ErrorBlock error={validateAction.error} title="校驗失敗" />
                </div>
              )}
            </Panel>
          )}

          {tab === 'versions' && (
            <>
              <Panel
                title="版本歷史（GET /episodes/{ep}/script/versions）"
                subtitle="每次寫入建立新版本，舊版永不覆蓋。"
                padded={false}
                actions={
                  <>
                    <button type="button" className="btn btn-sm" onClick={versionsRes.reload} disabled={versionsRes.loading}>
                      重新整理
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      onClick={loadDiff}
                      disabled={diffAction.pending || !versionsRes.data || versionsRes.data.length < 2}
                    >
                      {diffAction.pending ? '比對中…' : '比較最近兩個版本（diff）'}
                    </button>
                  </>
                }
              >
                {versionsRes.error && (
                  <div className="panel-body">
                    <ErrorBlock error={versionsRes.error} onRetry={versionsRes.reload} title="讀取版本列表失敗" />
                  </div>
                )}
                {versionsRes.loading && !versionsRes.data && (
                  <div className="panel-body">
                    <LoadingBlock label="讀取版本列表中…" />
                  </div>
                )}
                {versionsRes.data && versionsRes.data.length === 0 ? (
                  <EmptyState icon="◇" title="尚無已儲存版本" description="v0 為 skeleton；儲存草稿後會建立 v1。" />
                ) : (
                  versionsRes.data && <Table columns={versionColumns} rows={versionsRes.data} rowKey={(v) => String(v.version)} dense />
                )}
              </Panel>

              {diff && (
                <Panel
                  title={`v${diff.from_version} → v${diff.to_version} diff（GET /script/diff）`}
                  subtitle={diff.identical ? '兩版本完全相同' : `共 ${diff.changes.length} 項差異`}
                  padded={false}
                >
                  {diff.changes.length === 0 ? (
                    <EmptyState icon="◇" title="沒有差異" />
                  ) : (
                    <table className="table table-dense">
                      <thead>
                        <tr>
                          <th>op</th>
                          <th>path</th>
                          <th>before</th>
                          <th>after</th>
                        </tr>
                      </thead>
                      <tbody>
                        {diff.changes.map((change, index) => (
                          <tr key={`${change.path}-${index}`}>
                            <td>
                              <Badge tone={change.op === 'add' ? 'ok' : change.op === 'remove' ? 'danger' : 'warn'}>{change.op}</Badge>
                            </td>
                            <td className="mono small">{change.path}</td>
                            <td className="mono small">{JSON.stringify(change.before)}</td>
                            <td className="mono small">{JSON.stringify(change.after)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </Panel>
              )}
              {diffAction.error && <ErrorBlock error={diffAction.error} title="diff 失敗" />}
            </>
          )}
        </>
      )}
    </div>
  );
}
