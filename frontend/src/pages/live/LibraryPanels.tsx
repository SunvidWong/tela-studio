import { useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  Panel,
  StateBadge,
  Table,
  type Column,
} from '../../components/ui';
import { ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { Details, JsonBlock, Kv } from '../../components/LiveHelpers';
import { LibraryAssetPreview, LicenseBadge } from '../../components/LibraryAssetPreview';
import { api } from '../../lib/api';
import type {
  CharacterSimilarityOut,
  LibraryAssetOut,
  LibraryCharacterOut,
  LibraryLicenseUpdateResult,
  LibraryModelCreateBody,
  LibraryModelOut,
  LibraryModelUpdateBody,
  LibraryReferenceImage,
  LibrarySceneOut,
} from '../../lib/backendTypes';
import { formatBytes, formatTimestamp, parseCommaList } from '../../lib/format';
import { useAction, useLiveResource, usePrincipal } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

export const UPLOAD_MAX_BYTES = 25 * 1024 * 1024;

/** 參考圖輸入：每行「path | caption」（caption 選填）。 */
function parseRefLines(text: string): LibraryReferenceImage[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      const parts = line.split('|').map((part) => part.trim());
      const path = parts[0] ?? '';
      const caption = parts.slice(1).join(' | ').trim();
      return caption ? { path, caption } : { path };
    });
}

function refsToLines(refs: LibraryReferenceImage[]): string {
  return refs
    .map((ref) => {
      const caption = typeof ref.caption === 'string' ? ref.caption : '';
      return caption ? `${ref.path} | ${caption}` : ref.path;
    })
    .join('\n');
}

function RefsCell({ refs }: { refs: LibraryReferenceImage[] }) {
  if (refs.length === 0) return <span className="muted">—</span>;
  return (
    <div className="cell-sub mono small">
      {refs.slice(0, 2).map((ref) => (
        <div key={ref.path}>{ref.path}</div>
      ))}
      {refs.length > 2 && <div>…共 {refs.length} 張</div>}
    </div>
  );
}

function RefImagesNote() {
  return (
    <InfoNote tone="info">
      參考圖只儲存 <span className="mono">data_root</span> 相對路徑與 caption 等 metadata（
      <span className="mono">reference_images[].path</span>）；UI 不直接讀取外部路徑，目前後端也沒有參考圖內容端點（
      若要縮圖請先上傳到 Library assets 並使用 blob 預覽）。
    </InfoNote>
  );
}

function similarityTone(suggestion: string): 'ok' | 'warn' | 'danger' | 'neutral' {
  if (suggestion.includes('same_character')) return 'danger';
  if (suggestion.includes('related')) return 'warn';
  if (suggestion === 'distinct') return 'ok';
  return 'neutral';
}

/* ── 角色卡 ───────────────────────────────────────────────── */

export function CharactersPanel() {
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const simAction = useAction();
  const principalState = usePrincipal();
  const canSimilarity = principalState.isAdmin || principalState.hasScope('produce');
  const [statusFilter, setStatusFilter] = useState('');
  const [tagDraft, setTagDraft] = useState('');
  const [tagFilter, setTagFilter] = useState('');
  const res = useLiveResource(
    () =>
      api.listLibraryCharacters({
        status: statusFilter || undefined,
        tag: tagFilter || undefined,
        limit: 100,
      }),
    [statusFilter, tagFilter],
  );
  const rows = res.data ?? [];
  const busy = action.pending;

  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [expectedVersion, setExpectedVersion] = useState<number | null>(null);
  const [name, setName] = useState('');
  const [role, setRole] = useState('');
  const [description, setDescription] = useState('');
  const [appearance, setAppearance] = useState('');
  const [promptTokens, setPromptTokens] = useState('');
  const [refImages, setRefImages] = useState('');
  const [voiceId, setVoiceId] = useState('');
  const [tags, setTags] = useState('');
  const [notes, setNotes] = useState('');
  const [status, setStatus] = useState<'active' | 'archived'>('active');

  const [detail, setDetail] = useState<LibraryCharacterOut | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [simMode, setSimMode] = useState<'auto' | 'text' | 'image'>('auto');
  const [simResult, setSimResult] = useState<CharacterSimilarityOut | null>(null);
  const [simTargetId, setSimTargetId] = useState<string | null>(null);

  const resetForm = () => {
    setEditingId(null);
    setExpectedVersion(null);
    setName('');
    setRole('');
    setDescription('');
    setAppearance('');
    setPromptTokens('');
    setRefImages('');
    setVoiceId('');
    setTags('');
    setNotes('');
    setStatus('active');
  };

  const beginCreate = () => {
    resetForm();
    setShowForm(true);
  };

  const beginEdit = (row: LibraryCharacterOut) => {
    setEditingId(row.id);
    setExpectedVersion(row.version);
    setName(row.name);
    setRole(row.role ?? '');
    setDescription(row.description ?? '');
    setAppearance(row.appearance ?? '');
    setPromptTokens(row.prompt_tokens.join(', '));
    setRefImages(refsToLines(row.reference_images));
    setVoiceId(row.voice_id ?? '');
    setTags(row.tags.join(', '));
    setNotes(row.notes ?? '');
    setStatus(row.status === 'archived' ? 'archived' : 'active');
    setShowForm(true);
  };

  const submit = async () => {
    if (!name.trim()) {
      pushNotice('角色卡 name 為必填');
      return;
    }
    const payload = {
      name: name.trim(),
      role: role.trim() || null,
      description: description.trim() || null,
      appearance: appearance.trim() || null,
      prompt_tokens: parseCommaList(promptTokens),
      reference_images: parseRefLines(refImages),
      voice_id: voiceId.trim() || null,
      tags: parseCommaList(tags),
      status,
      notes: notes.trim() || null,
    };
    if (editingId) {
      const result = await action.run(() =>
        api.patchLibraryCharacter(editingId, { ...payload, expected_version: expectedVersion ?? undefined }),
      );
      if (result) {
        pushNotice(`已更新角色卡 ${result.name}（v${result.version}）`);
        setDetail(result);
        setShowForm(false);
        res.reload();
      }
      return;
    }
    const result = await action.run(() => api.createLibraryCharacter(payload));
    if (result) {
      pushNotice(`已建立角色卡 ${result.name}（${result.id}）`);
      setDetail(result);
      setShowForm(false);
      res.reload();
    }
  };

  const openDetail = async (row: LibraryCharacterOut) => {
    const result = await action.run(() => api.getLibraryCharacter(row.id));
    if (result) setDetail(result);
  };

  const toggleArchive = async (row: LibraryCharacterOut) => {
    const next = row.status === 'archived' ? 'active' : 'archived';
    const result = await action.run(() =>
      api.patchLibraryCharacter(row.id, { status: next, expected_version: row.version }),
    );
    if (result) {
      pushNotice(`角色卡 ${result.name} 狀態 → ${result.status}（v${result.version}）`);
      res.reload();
    }
  };

  const remove = async (row: LibraryCharacterOut) => {
    const result = await action.run(() => api.deleteLibraryCharacter(row.id));
    if (result) {
      pushNotice(`已刪除角色卡 ${row.name}（${result.already_deleted ? '已刪除過' : '軟刪除'}；${result.deleted_at ?? '—'}）`);
      setConfirmDeleteId(null);
      if (detail?.id === row.id) setDetail(null);
      if (simTargetId === row.id) {
        setSimResult(null);
        setSimTargetId(null);
      }
      res.reload();
    }
  };

  const findSimilar = async (row: LibraryCharacterOut) => {
    setSimTargetId(row.id);
    const result = await simAction.run(() =>
      api.characterSimilarity(row.id, { mode: simMode, include_details: true }),
    );
    if (result) {
      setSimResult(result);
      pushNotice(
        `角色相似度 ${result.name}：backend ${result.backend}，reliability ${result.reliability}，advisory=${String(result.advisory)}，best_match ${result.best_match?.candidate.name ?? '—'}（${result.best_match?.score ?? '—'}）`,
      );
    }
  };

  const columns: Column<LibraryCharacterOut>[] = [
    {
      key: 'name',
      header: '角色卡',
      render: (row) => (
        <div>
          <div className="cell-strong">{row.name}</div>
          <div className="cell-sub mono">
            {row.id} · {row.role ?? '—'} · v{row.version}
          </div>
        </div>
      ),
    },
    {
      key: 'refs',
      header: '參考圖 metadata',
      render: (row) => <RefsCell refs={row.reference_images} />,
    },
    {
      key: 'tags',
      header: 'tags / tokens',
      render: (row) => (
        <div className="inline-tags">
          {row.tags.slice(0, 3).map((item) => (
            <Badge key={item} tone="neutral">
              #{item}
            </Badge>
          ))}
          {row.prompt_tokens.length > 0 && <span className="cell-sub mono">{row.prompt_tokens.join(', ')}</span>}
        </div>
      ),
    },
    { key: 'status', header: '狀態', render: (row) => <StateBadge state={row.status} /> },
    {
      key: 'updated',
      header: 'updated_at',
      render: (row) => <span className="mono small">{formatTimestamp(row.updated_at)}</span>,
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (row) => (
        <div className="inline-btns">
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void openDetail(row)}>
            詳情
          </button>
          {canSimilarity && (
            <button
              type="button"
              className="btn btn-sm"
              disabled={simAction.pending}
              onClick={() => void findSimilar(row)}
            >
              找相似
            </button>
          )}
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => beginEdit(row)}>
            編輯
          </button>
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void toggleArchive(row)}>
            {row.status === 'archived' ? '取消封存' : '封存'}
          </button>
          {confirmDeleteId === row.id ? (
            <button type="button" className="btn btn-sm btn-danger" disabled={busy} onClick={() => void remove(row)}>
              確認刪除
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy}
              onClick={() => setConfirmDeleteId(row.id)}
            >
              刪除
            </button>
          )}
        </div>
      ),
    },
  ];

  return (
    <>
      <NoticeBar notice={notice} />
      <Panel
        title="角色卡（GET/POST/PATCH/DELETE /library/characters）"
        subtitle="GET 列表（status／tag 篩選）、POST 建立、GET/PATCH/DELETE /library/characters/{id}；PATCH 帶 expected_version（409 stale_version／name_conflict），422 驗證錯誤顯示；「找相似」呼叫 POST /library/characters/{id}/similarity（produce／admin；顯示 advisory／reliability）；需要 produce 或 admin scope 寫入、read 讀取。"
        padded={false}
        actions={
          <>
            <label className="live-form-field">
              <span>status</span>
              <select
                className="input live-inline-input"
                value={statusFilter}
                onChange={(event) => setStatusFilter(event.target.value)}
              >
                <option value="">全部</option>
                <option value="active">active</option>
                <option value="archived">archived</option>
              </select>
            </label>
            <label className="live-form-field">
              <span>tag</span>
              <input
                className="input live-inline-input"
                value={tagDraft}
                onChange={(event) => setTagDraft(event.target.value)}
                placeholder="主角"
              />
            </label>
            <button
              type="button"
              className="btn btn-sm"
              disabled={res.loading}
              onClick={() => setTagFilter(tagDraft.trim())}
            >
              套用 tag
            </button>
            <button type="button" className="btn btn-sm" onClick={res.reload} disabled={res.loading}>
              {res.loading ? '載入中…' : '重新整理'}
            </button>
            <button type="button" className="btn btn-sm btn-primary" onClick={beginCreate}>
              ＋ 新增角色卡
            </button>
            <label className="live-form-field">
              <span>相似度 mode</span>
              <select
                className="input live-inline-input"
                value={simMode}
                onChange={(event) => setSimMode(event.target.value as 'auto' | 'text' | 'image')}
              >
                <option value="auto">auto</option>
                <option value="text">text</option>
                <option value="image">image</option>
              </select>
            </label>
          </>
        }
      >
        {showForm && (
          <div className="live-form-inline">
            <div className="cell-strong">
              {editingId ? `編輯角色卡 ${editingId}（PATCH；expected_version ${expectedVersion ?? '—'}）` : '新增角色卡（POST /library/characters）'}
            </div>
            <div className="live-form-grid">
              <label className="live-form-field">
                <span>name（必填）</span>
                <input className="input" value={name} onChange={(event) => setName(event.target.value)} />
              </label>
              <label className="live-form-field">
                <span>role</span>
                <input className="input" value={role} onChange={(event) => setRole(event.target.value)} placeholder="ollie" />
              </label>
              <label className="live-form-field">
                <span>voice_id</span>
                <input className="input mono" value={voiceId} onChange={(event) => setVoiceId(event.target.value)} placeholder="voice_..." />
              </label>
              <label className="live-form-field">
                <span>status</span>
                <select
                  className="input"
                  value={status}
                  onChange={(event) => setStatus(event.target.value as 'active' | 'archived')}
                >
                  <option value="active">active</option>
                  <option value="archived">archived</option>
                </select>
              </label>
              <label className="live-form-field live-form-wide">
                <span>description</span>
                <textarea className="editor-area" rows={2} value={description} onChange={(event) => setDescription(event.target.value)} />
              </label>
              <label className="live-form-field live-form-wide">
                <span>appearance（外觀描述，影響 Q2 審核清單）</span>
                <textarea className="editor-area" rows={2} value={appearance} onChange={(event) => setAppearance(event.target.value)} />
              </label>
              <label className="live-form-field">
                <span>prompt_tokens（逗號分隔）</span>
                <input className="input" value={promptTokens} onChange={(event) => setPromptTokens(event.target.value)} />
              </label>
              <label className="live-form-field">
                <span>tags（逗號分隔）</span>
                <input className="input" value={tags} onChange={(event) => setTags(event.target.value)} />
              </label>
              <label className="live-form-field live-form-wide">
                <span>reference_images（每行 path | caption；data_root 相對路徑）</span>
                <textarea
                  className="editor-area mono"
                  rows={3}
                  value={refImages}
                  onChange={(event) => setRefImages(event.target.value)}
                  placeholder={'library/characters/ollie/ref_01.png | 正面全身\nlibrary/characters/ollie/ref_02.png'}
                />
              </label>
              <label className="live-form-field live-form-wide">
                <span>notes</span>
                <textarea className="editor-area" rows={2} value={notes} onChange={(event) => setNotes(event.target.value)} />
              </label>
            </div>
            <ActionRow>
              <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void submit()}>
                {busy ? '送出中…' : editingId ? '儲存變更（PATCH）' : '建立角色卡（POST）'}
              </button>
              <button type="button" className="btn" onClick={() => setShowForm(false)}>
                取消
              </button>
              <span className="cell-sub">409 expected_version（stale_version）／name_conflict、422 驗證、401／403 scope 都會顯示於下方。</span>
            </ActionRow>
          </div>
        )}

        {action.error && <ErrorBlock error={action.error} title="角色卡操作失敗" />}
        {simAction.error && <ErrorBlock error={simAction.error} title="角色相似度分析失敗" />}
        {!canSimilarity && principalState.principal && (
          <div className="panel-body">
            <InfoNote tone="info">
              「找相似」（POST /library/characters/&#123;id&#125;/similarity）需要 produce 或 admin scope；目前 token 隱藏按鈕（後端仍會 403 兜底）。
            </InfoNote>
          </div>
        )}
        {busy && <LoadingBlock label="後端處理中…" />}
        {simAction.pending && <LoadingBlock label="角色相似度分析中…" />}
        {res.loading && !res.data && (
          <div className="panel-body">
            <LoadingBlock label="讀取角色卡中…" />
          </div>
        )}
        {res.error && (
          <div className="panel-body">
            <ErrorBlock error={res.error} onRetry={res.reload} title="讀取角色卡失敗" />
          </div>
        )}
        {res.data && rows.length === 0 && (
          <EmptyState icon="☺" title="後端尚無角色卡" description="點「新增角色卡」建立第一張；需要 produce 或 admin scope。" />
        )}
        {rows.length > 0 && <Table columns={columns} rows={rows} rowKey={(row) => row.id} dense />}
        <div className="panel-body">
          <RefImagesNote />
          {simResult && (
            <div className="result-box">
              <div className="inline-tags">
                <Badge tone="info">
                  角色相似度（POST /library/characters/{simResult.character_id}/similarity）
                </Badge>
                <Badge tone={simResult.reliability === 'high' ? 'ok' : 'warn'}>
                  reliability：{simResult.reliability}
                </Badge>
                <Badge tone={simResult.advisory ? 'warn' : 'ok'}>advisory={String(simResult.advisory)}</Badge>
                <Badge tone={simResult.semantic ? 'ok' : 'muted'}>semantic={String(simResult.semantic)}</Badge>
                <button type="button" className="btn btn-sm" onClick={() => setSimResult(null)}>
                  關閉
                </button>
              </div>
              {simResult.advisory && (
                <InfoNote tone="warn">
                  advisory／reliability=low：此結果來自 {simResult.backend} 後端（{simResult.provider}/{simResult.model} {simResult.model_version}），
                  不是學習型語意判定，suggestion 以 advisory_ 前綴標示，僅供人工參考。
                </InfoNote>
              )}
              <div className="kv-grid">
                <Kv k="角色" v={`${simResult.name}（${simResult.character_id}）`} mono />
                <Kv k="backend / provider" v={`${simResult.backend} / ${simResult.provider}`} mono />
                <Kv k="model / version" v={`${simResult.model} / ${simResult.model_version}`} mono />
                <Kv k="mode" v={simResult.mode} mono />
                <Kv k="thresholds" v={`duplicate ${simResult.thresholds.duplicate} · related ${simResult.thresholds.related}`} mono />
                <Kv k="compared_count / truncated" v={`${simResult.compared_count} / ${String(simResult.truncated)}`} mono />
                <Kv k="reference_images_considered" v={String(simResult.reference_images_considered)} mono />
                <Kv k="missing_reference_images" v={simResult.missing_reference_images.join('、') || '—'} mono />
                <Kv k="computed_at" v={formatTimestamp(simResult.computed_at)} mono />
              </div>
              {simResult.best_match && (
                <div className="cell-sub">
                  best_match：{simResult.best_match.candidate.name}（{simResult.best_match.candidate.id}）score {simResult.best_match.score} →{' '}
                  <Badge tone={similarityTone(simResult.best_match.suggestion)}>{simResult.best_match.suggestion}</Badge>
                </div>
              )}
              {simResult.suggestions.length > 0 && (
                <>
                  <div className="cell-strong" style={{ marginTop: 8 }}>suggestions</div>
                  <ul className="plain-list">
                    {simResult.suggestions.map((item) => (
                      <li key={item.character_id}>
                        <span className="mono">{item.character_id}</span> {item.name} · score {item.score} ·{' '}
                        <Badge tone={similarityTone(item.suggestion)}>{item.suggestion}</Badge>
                      </li>
                    ))}
                  </ul>
                </>
              )}
              {simResult.comparisons.length > 0 && (
                <Table
                  columns={[
                    {
                      key: 'candidate',
                      header: 'candidate',
                      render: (item) => (
                        <div>
                          <div className="cell-strong">{item.candidate.name}</div>
                          <div className="cell-sub mono small">
                            {item.candidate.id} · {item.candidate.role ?? '—'} · refs {item.candidate.reference_image_count}
                          </div>
                        </div>
                      ),
                    },
                    {
                      key: 'score',
                      header: 'score',
                      render: (item) => <span className="mono">{item.score}</span>,
                    },
                    {
                      key: 'suggestion',
                      header: 'suggestion',
                      render: (item) => (
                        <div className="inline-tags">
                          <Badge tone={similarityTone(item.suggestion)}>{item.suggestion}</Badge>
                          {item.within_threshold && <Badge tone="danger">within_threshold</Badge>}
                          {item.advisory && <Badge tone="warn">advisory</Badge>}
                        </div>
                      ),
                    },
                    {
                      key: 'details',
                      header: 'components / details',
                      render: (item) =>
                        item.components || item.details ? (
                          <Details summary="details">
                            <JsonBlock value={{ components: item.components, details: item.details }} maxHeight={160} />
                          </Details>
                        ) : (
                          <span className="muted">—</span>
                        ),
                    },
                  ]}
                  rows={simResult.comparisons}
                  rowKey={(item) => item.candidate.id}
                  dense
                />
              )}
              {simResult.notes && simResult.notes.length > 0 && (
                <ul className="plain-list">
                  {simResult.notes.map((note) => (
                    <li key={note} className="cell-sub">{note}</li>
                  ))}
                </ul>
              )}
              <Details summary="相似度 JSON">
                <JsonBlock value={simResult} maxHeight={240} />
              </Details>
            </div>
          )}
          {detail && (
            <div className="result-box">
              <div className="inline-tags">
                <Badge tone="info">角色卡詳情（GET /library/characters/{detail.id}）</Badge>
                <StateBadge state={detail.status} />
                <button type="button" className="btn btn-sm" onClick={() => setDetail(null)}>
                  關閉
                </button>
              </div>
              <div className="kv-grid">
                <Kv k="name / role" v={`${detail.name} · ${detail.role ?? '—'}`} />
                <Kv k="voice_id" v={detail.voice_id ?? '—'} mono />
                <Kv k="prompt_tokens" v={detail.prompt_tokens.join('、') || '—'} mono />
                <Kv k="tags" v={detail.tags.join('、') || '—'} />
                <Kv k="version" v={`v${detail.version} · updated_by ${detail.updated_by ?? '—'}`} mono />
                <Kv k="updated_at" v={formatTimestamp(detail.updated_at)} mono />
              </div>
              <div className="cell-sub">reference_images（metadata only）</div>
              {detail.reference_images.length === 0 ? (
                <div className="muted">（無參考圖）</div>
              ) : (
                <ul className="plain-list">
                  {detail.reference_images.map((ref) => (
                    <li key={ref.path}>
                      <span className="mono">{ref.path}</span>
                      {ref.caption ? ` — ${ref.caption}` : ''}
                      {ref.label ? `（label ${ref.label}）` : ''}
                    </li>
                  ))}
                </ul>
              )}
              <details className="result-box">
                <summary className="cell-strong" style={{ cursor: 'pointer' }}>
                  原始 JSON
                </summary>
                <JsonBlock value={detail} />
              </details>
            </div>
          )}
        </div>
      </Panel>
    </>
  );
}

/* ── 場景卡 ───────────────────────────────────────────────── */

export function ScenesPanel() {
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const [statusFilter, setStatusFilter] = useState('');
  const [tagDraft, setTagDraft] = useState('');
  const [tagFilter, setTagFilter] = useState('');
  const res = useLiveResource(
    () =>
      api.listLibraryScenes({
        status: statusFilter || undefined,
        tag: tagFilter || undefined,
        limit: 100,
      }),
    [statusFilter, tagFilter],
  );
  const rows = res.data ?? [];
  const busy = action.pending;

  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [expectedVersion, setExpectedVersion] = useState<number | null>(null);
  const [name, setName] = useState('');
  const [location, setLocation] = useState('');
  const [timeOfDay, setTimeOfDay] = useState('');
  const [lighting, setLighting] = useState('');
  const [description, setDescription] = useState('');
  const [promptTokens, setPromptTokens] = useState('');
  const [refImages, setRefImages] = useState('');
  const [tags, setTags] = useState('');
  const [notes, setNotes] = useState('');
  const [status, setStatus] = useState<'active' | 'archived'>('active');

  const [detail, setDetail] = useState<LibrarySceneOut | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const resetForm = () => {
    setEditingId(null);
    setExpectedVersion(null);
    setName('');
    setLocation('');
    setTimeOfDay('');
    setLighting('');
    setDescription('');
    setPromptTokens('');
    setRefImages('');
    setTags('');
    setNotes('');
    setStatus('active');
  };

  const beginCreate = () => {
    resetForm();
    setShowForm(true);
  };

  const beginEdit = (row: LibrarySceneOut) => {
    setEditingId(row.id);
    setExpectedVersion(row.version);
    setName(row.name);
    setLocation(row.location ?? '');
    setTimeOfDay(row.time_of_day ?? '');
    setLighting(row.lighting ?? '');
    setDescription(row.description ?? '');
    setPromptTokens(row.prompt_tokens.join(', '));
    setRefImages(refsToLines(row.reference_images));
    setTags(row.tags.join(', '));
    setNotes(row.notes ?? '');
    setStatus(row.status === 'archived' ? 'archived' : 'active');
    setShowForm(true);
  };

  const submit = async () => {
    if (!name.trim()) {
      pushNotice('場景卡 name 為必填');
      return;
    }
    const payload = {
      name: name.trim(),
      location: location.trim() || null,
      time_of_day: timeOfDay.trim() || null,
      lighting: lighting.trim() || null,
      description: description.trim() || null,
      prompt_tokens: parseCommaList(promptTokens),
      reference_images: parseRefLines(refImages),
      tags: parseCommaList(tags),
      status,
      notes: notes.trim() || null,
    };
    if (editingId) {
      const result = await action.run(() =>
        api.patchLibraryScene(editingId, { ...payload, expected_version: expectedVersion ?? undefined }),
      );
      if (result) {
        pushNotice(`已更新場景卡 ${result.name}（v${result.version}）`);
        setDetail(result);
        setShowForm(false);
        res.reload();
      }
      return;
    }
    const result = await action.run(() => api.createLibraryScene(payload));
    if (result) {
      pushNotice(`已建立場景卡 ${result.name}（${result.id}）`);
      setDetail(result);
      setShowForm(false);
      res.reload();
    }
  };

  const openDetail = async (row: LibrarySceneOut) => {
    const result = await action.run(() => api.getLibraryScene(row.id));
    if (result) setDetail(result);
  };

  const remove = async (row: LibrarySceneOut) => {
    const result = await action.run(() => api.deleteLibraryScene(row.id));
    if (result) {
      pushNotice(`已刪除場景卡 ${row.name}（${result.already_deleted ? '已刪除過' : '軟刪除'}）`);
      setConfirmDeleteId(null);
      if (detail?.id === row.id) setDetail(null);
      res.reload();
    }
  };

  const columns: Column<LibrarySceneOut>[] = [
    {
      key: 'name',
      header: '場景卡',
      render: (row) => (
        <div>
          <div className="cell-strong">{row.name}</div>
          <div className="cell-sub mono">
            {row.id} · v{row.version}
          </div>
          <div className="cell-sub">
            {row.location ?? '—'} · {row.time_of_day ?? '—'} · {row.lighting ?? '—'}
          </div>
        </div>
      ),
    },
    {
      key: 'refs',
      header: '參考圖 metadata',
      render: (row) => <RefsCell refs={row.reference_images} />,
    },
    {
      key: 'tags',
      header: 'tags',
      render: (row) => (
        <div className="inline-tags">
          {row.tags.slice(0, 3).map((item) => (
            <Badge key={item} tone="neutral">
              #{item}
            </Badge>
          ))}
          {row.prompt_tokens.length > 0 && <span className="cell-sub mono">{row.prompt_tokens.join(', ')}</span>}
        </div>
      ),
    },
    { key: 'status', header: '狀態', render: (row) => <StateBadge state={row.status} /> },
    {
      key: 'updated',
      header: 'updated_at',
      render: (row) => <span className="mono small">{formatTimestamp(row.updated_at)}</span>,
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (row) => (
        <div className="inline-btns">
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void openDetail(row)}>
            詳情
          </button>
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => beginEdit(row)}>
            編輯
          </button>
          {confirmDeleteId === row.id ? (
            <button type="button" className="btn btn-sm btn-danger" disabled={busy} onClick={() => void remove(row)}>
              確認刪除
            </button>
          ) : (
            <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setConfirmDeleteId(row.id)}>
              刪除
            </button>
          )}
        </div>
      ),
    },
  ];

  return (
    <>
      <NoticeBar notice={notice} />
      <Panel
        title="場景卡（GET/POST/PATCH/DELETE /library/scenes）"
        subtitle="GET 列表（status／tag 篩選）、POST 建立、GET/PATCH/DELETE /library/scenes/{id}；PATCH 帶 expected_version（409 stale_version／name_conflict）。"
        padded={false}
        actions={
          <>
            <label className="live-form-field">
              <span>status</span>
              <select
                className="input live-inline-input"
                value={statusFilter}
                onChange={(event) => setStatusFilter(event.target.value)}
              >
                <option value="">全部</option>
                <option value="active">active</option>
                <option value="archived">archived</option>
              </select>
            </label>
            <label className="live-form-field">
              <span>tag</span>
              <input
                className="input live-inline-input"
                value={tagDraft}
                onChange={(event) => setTagDraft(event.target.value)}
                placeholder="常設場景"
              />
            </label>
            <button type="button" className="btn btn-sm" disabled={res.loading} onClick={() => setTagFilter(tagDraft.trim())}>
              套用 tag
            </button>
            <button type="button" className="btn btn-sm" onClick={res.reload} disabled={res.loading}>
              {res.loading ? '載入中…' : '重新整理'}
            </button>
            <button type="button" className="btn btn-sm btn-primary" onClick={beginCreate}>
              ＋ 新增場景卡
            </button>
          </>
        }
      >
        {showForm && (
          <div className="live-form-inline">
            <div className="cell-strong">
              {editingId ? `編輯場景卡 ${editingId}（expected_version ${expectedVersion ?? '—'}）` : '新增場景卡（POST /library/scenes）'}
            </div>
            <div className="live-form-grid">
              <label className="live-form-field">
                <span>name（必填）</span>
                <input className="input" value={name} onChange={(event) => setName(event.target.value)} />
              </label>
              <label className="live-form-field">
                <span>location</span>
                <input className="input" value={location} onChange={(event) => setLocation(event.target.value)} />
              </label>
              <label className="live-form-field">
                <span>time_of_day</span>
                <input className="input" value={timeOfDay} onChange={(event) => setTimeOfDay(event.target.value)} placeholder="day / morning" />
              </label>
              <label className="live-form-field">
                <span>lighting</span>
                <input className="input" value={lighting} onChange={(event) => setLighting(event.target.value)} placeholder="bright sunny" />
              </label>
              <label className="live-form-field">
                <span>status</span>
                <select
                  className="input"
                  value={status}
                  onChange={(event) => setStatus(event.target.value as 'active' | 'archived')}
                >
                  <option value="active">active</option>
                  <option value="archived">archived</option>
                </select>
              </label>
              <label className="live-form-field">
                <span>prompt_tokens（逗號分隔）</span>
                <input className="input" value={promptTokens} onChange={(event) => setPromptTokens(event.target.value)} />
              </label>
              <label className="live-form-field">
                <span>tags（逗號分隔）</span>
                <input className="input" value={tags} onChange={(event) => setTags(event.target.value)} />
              </label>
              <label className="live-form-field live-form-wide">
                <span>description</span>
                <textarea className="editor-area" rows={2} value={description} onChange={(event) => setDescription(event.target.value)} />
              </label>
              <label className="live-form-field live-form-wide">
                <span>reference_images（每行 path | caption）</span>
                <textarea
                  className="editor-area mono"
                  rows={3}
                  value={refImages}
                  onChange={(event) => setRefImages(event.target.value)}
                  placeholder={'library/scenes/garden/ref_01.png | 晴天全景'}
                />
              </label>
              <label className="live-form-field live-form-wide">
                <span>notes</span>
                <textarea className="editor-area" rows={2} value={notes} onChange={(event) => setNotes(event.target.value)} />
              </label>
            </div>
            <ActionRow>
              <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void submit()}>
                {busy ? '送出中…' : editingId ? '儲存變更（PATCH）' : '建立場景卡（POST）'}
              </button>
              <button type="button" className="btn" onClick={() => setShowForm(false)}>
                取消
              </button>
            </ActionRow>
          </div>
        )}

        {action.error && <ErrorBlock error={action.error} title="場景卡操作失敗" />}
        {busy && <LoadingBlock label="後端處理中…" />}
        {res.loading && !res.data && (
          <div className="panel-body">
            <LoadingBlock label="讀取場景卡中…" />
          </div>
        )}
        {res.error && (
          <div className="panel-body">
            <ErrorBlock error={res.error} onRetry={res.reload} title="讀取場景卡失敗" />
          </div>
        )}
        {res.data && rows.length === 0 && (
          <EmptyState icon="▣" title="後端尚無場景卡" description="點「新增場景卡」建立第一張；需要 produce 或 admin scope。" />
        )}
        {rows.length > 0 && <Table columns={columns} rows={rows} rowKey={(row) => row.id} dense />}
        <div className="panel-body">
          <RefImagesNote />
          {detail && (
            <div className="result-box">
              <div className="inline-tags">
                <Badge tone="info">場景卡詳情（GET /library/scenes/{detail.id}）</Badge>
                <StateBadge state={detail.status} />
                <button type="button" className="btn btn-sm" onClick={() => setDetail(null)}>
                  關閉
                </button>
              </div>
              <div className="kv-grid">
                <Kv k="name / location" v={`${detail.name} · ${detail.location ?? '—'}`} />
                <Kv k="time_of_day / lighting" v={`${detail.time_of_day ?? '—'} / ${detail.lighting ?? '—'}`} />
                <Kv k="prompt_tokens" v={detail.prompt_tokens.join('、') || '—'} mono />
                <Kv k="tags" v={detail.tags.join('、') || '—'} />
                <Kv k="version" v={`v${detail.version} · updated_by ${detail.updated_by ?? '—'}`} mono />
                <Kv k="updated_at" v={formatTimestamp(detail.updated_at)} mono />
              </div>
              <JsonBlock value={detail} maxHeight={240} />
            </div>
          )}
        </div>
      </Panel>
    </>
  );
}

/* ── 模型註冊（checkpoint / LoRA） ────────────────────────── */

export function ModelsRegistryPanel() {
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const [kindFilter, setKindFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [licenseFilter, setLicenseFilter] = useState('');
  const res = useLiveResource(
    () =>
      api.listLibraryModels({
        kind: kindFilter || undefined,
        status: statusFilter || undefined,
        license_status: licenseFilter || undefined,
        limit: 100,
      }),
    [kindFilter, statusFilter, licenseFilter],
  );
  const rows = res.data ?? [];
  const busy = action.pending;

  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingKind, setEditingKind] = useState<'checkpoint' | 'lora'>('checkpoint');
  const [expectedVersion, setExpectedVersion] = useState<number | null>(null);
  const [kind, setKind] = useState<'checkpoint' | 'lora'>('checkpoint');
  const [name, setName] = useState('');
  const [path, setPath] = useState('');
  const [baseModel, setBaseModel] = useState('');
  const [triggerWord, setTriggerWord] = useState('');
  const [strength, setStrength] = useState('');
  const [licenseStatus, setLicenseStatus] = useState('unverified');
  const [notes, setNotes] = useState('');
  const [tags, setTags] = useState('');

  const [detail, setDetail] = useState<LibraryModelOut | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const resetForm = () => {
    setEditingId(null);
    setExpectedVersion(null);
    setEditingKind('checkpoint');
    setKind('checkpoint');
    setName('');
    setPath('');
    setBaseModel('');
    setTriggerWord('');
    setStrength('');
    setLicenseStatus('unverified');
    setNotes('');
    setTags('');
  };

  const beginCreate = () => {
    resetForm();
    setShowForm(true);
  };

  const beginEdit = (row: LibraryModelOut) => {
    setEditingId(row.id);
    setEditingKind(row.kind === 'lora' ? 'lora' : 'checkpoint');
    setExpectedVersion(row.version);
    setKind(row.kind === 'lora' ? 'lora' : 'checkpoint');
    setName(row.name);
    setPath(row.path);
    setBaseModel(row.base_model ?? '');
    setTriggerWord(row.trigger_word ?? '');
    setStrength(row.recommended_strength !== null ? String(row.recommended_strength) : '');
    setLicenseStatus(row.license_status);
    setNotes(row.notes ?? '');
    setTags(row.tags.join(', '));
    setShowForm(true);
  };

  const parseStrength = (): number | null | 'invalid' => {
    if (!strength.trim()) return null;
    const value = Number(strength);
    if (!Number.isFinite(value) || value < 0 || value > 2) return 'invalid';
    return value;
  };

  const submit = async () => {
    if (!name.trim() || !path.trim()) {
      pushNotice('name 與 path 為必填（path 為 data_root 相對路徑）');
      return;
    }
    const parsedStrength = parseStrength();
    if (parsedStrength === 'invalid') {
      pushNotice('recommended_strength 需在 0..2 之間');
      return;
    }
    if (editingId) {
      const body: LibraryModelUpdateBody = {
        name: name.trim(),
        path: path.trim(),
        base_model: baseModel.trim() || null,
        trigger_word: triggerWord.trim() || null,
        recommended_strength: parsedStrength,
        notes: notes.trim() || null,
        tags: parseCommaList(tags),
        expected_version: expectedVersion ?? undefined,
      };
      const result = await action.run(() =>
        editingKind === 'checkpoint'
          ? api.patchLibraryCheckpoint(editingId, body)
          : api.patchLibraryLora(editingId, body),
      );
      if (result) {
        pushNotice(`已更新 ${result.kind} ${result.name}（v${result.version}；availability=${String(result.availability)}）`);
        setDetail(result);
        setShowForm(false);
        res.reload();
      }
      return;
    }
    const createBody: LibraryModelCreateBody = {
      name: name.trim(),
      kind,
      path: path.trim(),
      base_model: baseModel.trim() || null,
      trigger_word: triggerWord.trim() || null,
      recommended_strength: parsedStrength,
      license_status: licenseStatus as LibraryModelCreateBody['license_status'],
      notes: notes.trim() || null,
      tags: parseCommaList(tags),
    };
    const result = await action.run(() =>
      kind === 'checkpoint'
        ? api.createLibraryCheckpoint(createBody)
        : api.createLibraryLora(createBody),
    );
    if (result) {
      pushNotice(
        `已註冊 ${result.kind} ${result.name}（${result.id}；availability=${String(result.availability)}）`,
      );
      setDetail(result);
      setShowForm(false);
      res.reload();
    }
  };

  const openDetail = async (row: LibraryModelOut) => {
    const result = await action.run(() => api.getLibraryModel(row.id));
    if (result) setDetail(result);
  };

  const remove = async (row: LibraryModelOut) => {
    const result = await action.run(() =>
      row.kind === 'lora' ? api.deleteLibraryLora(row.id) : api.deleteLibraryCheckpoint(row.id),
    );
    if (result) {
      pushNotice(`已刪除 ${row.kind} ${row.name}（${result.already_deleted ? '已刪除過' : '軟刪除'}）`);
      setConfirmDeleteId(null);
      if (detail?.id === row.id) setDetail(null);
      res.reload();
    }
  };

  const columns: Column<LibraryModelOut>[] = [
    {
      key: 'name',
      header: '模型',
      render: (row) => (
        <div>
          <div className="cell-strong">{row.name}</div>
          <div className="cell-sub mono">
            {row.id} · v{row.version}
          </div>
          <Badge tone={row.kind === 'lora' ? 'p0launch' : 'p0mvp'}>{row.kind}</Badge>
        </div>
      ),
    },
    {
      key: 'path',
      header: 'path / availability',
      render: (row) => (
        <div>
          <div className="mono small">{row.path}</div>
          {row.availability ? (
            <Badge tone="ok" dot>
              availability=true
            </Badge>
          ) : (
            <Badge tone="danger" dot>
              availability=false（檔案不存在／不可用）
            </Badge>
          )}
        </div>
      ),
    },
    {
      key: 'meta',
      header: 'base / trigger / strength',
      render: (row) => (
        <span className="cell-sub mono small">
          {row.base_model ?? '—'} · {row.trigger_word ?? '—'} · strength {row.recommended_strength ?? '—'}
        </span>
      ),
    },
    {
      key: 'license',
      header: 'license_status',
      render: (row) => (
        <div>
          <LicenseBadge status={row.license_status} />
          <div className="cell-sub">{row.license.verified_by ?? '—'}</div>
        </div>
      ),
    },
    { key: 'status', header: '註冊狀態', render: (row) => <StateBadge state={row.status} /> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (row) => (
        <div className="inline-btns">
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void openDetail(row)}>
            詳情
          </button>
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => beginEdit(row)}>
            編輯
          </button>
          {confirmDeleteId === row.id ? (
            <button type="button" className="btn btn-sm btn-danger" disabled={busy} onClick={() => void remove(row)}>
              確認刪除
            </button>
          ) : (
            <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setConfirmDeleteId(row.id)}>
              刪除
            </button>
          )}
        </div>
      ),
    },
  ];

  return (
    <>
      <NoticeBar notice={notice} />
      <Panel
        title="模型註冊：檢查點／LoRA（GET/POST/PATCH/DELETE /library/checkpoints|loras|models）"
        subtitle="列表與篩選（kind／status／license_status）、註冊表單（name／kind／path／base_model／license_status／trigger_word／recommended_strength／notes）、編輯與刪除；path 必須是 data_root 內相對路徑，不存在時 availability=false 會明確標示；licence 需用 /library/assets/{id}/license 變更。"
        padded={false}
        actions={
          <>
            <label className="live-form-field">
              <span>kind</span>
              <select className="input live-inline-input" value={kindFilter} onChange={(event) => setKindFilter(event.target.value)}>
                <option value="">全部</option>
                <option value="checkpoint">checkpoint</option>
                <option value="lora">lora</option>
              </select>
            </label>
            <label className="live-form-field">
              <span>status</span>
              <input
                className="input live-inline-input"
                value={statusFilter}
                onChange={(event) => setStatusFilter(event.target.value)}
                placeholder="registered"
              />
            </label>
            <label className="live-form-field">
              <span>license</span>
              <select
                className="input live-inline-input"
                value={licenseFilter}
                onChange={(event) => setLicenseFilter(event.target.value)}
              >
                <option value="">全部</option>
                <option value="unverified">unverified</option>
                <option value="verified">verified</option>
                <option value="restricted">restricted</option>
                <option value="rejected">rejected</option>
              </select>
            </label>
            <button type="button" className="btn btn-sm" onClick={res.reload} disabled={res.loading}>
              {res.loading ? '載入中…' : '重新整理'}
            </button>
            <button type="button" className="btn btn-sm btn-primary" onClick={beginCreate}>
              ＋ 註冊模型
            </button>
          </>
        }
      >
        {showForm && (
          <div className="live-form-inline">
            <div className="cell-strong">
              {editingId
                ? `編輯 ${editingKind} ${editingId}（PATCH；expected_version ${expectedVersion ?? '—'}）`
                : '註冊模型（POST /library/checkpoints 或 /library/loras）'}
            </div>
            <div className="live-form-grid">
              <label className="live-form-field">
                <span>kind（建立時選）</span>
                <select
                  className="input"
                  value={editingId ? editingKind : kind}
                  onChange={(event) => setKind(event.target.value as 'checkpoint' | 'lora')}
                  disabled={Boolean(editingId)}
                >
                  <option value="checkpoint">checkpoint</option>
                  <option value="lora">lora</option>
                </select>
              </label>
              <label className="live-form-field">
                <span>name（必填）</span>
                <input className="input" value={name} onChange={(event) => setName(event.target.value)} />
              </label>
              <label className="live-form-field live-form-wide">
                <span>path（必填；data_root 相對路徑，例 models/checkpoints/h3-int4-fast8.safetensors）</span>
                <input className="input mono" value={path} onChange={(event) => setPath(event.target.value)} />
              </label>
              <label className="live-form-field">
                <span>base_model</span>
                <input className="input" value={baseModel} onChange={(event) => setBaseModel(event.target.value)} />
              </label>
              <label className="live-form-field">
                <span>trigger_word（如 3dsrx；lora 用）</span>
                <input className="input mono" value={triggerWord} onChange={(event) => setTriggerWord(event.target.value)} />
              </label>
              <label className="live-form-field">
                <span>recommended_strength（0..2）</span>
                <input className="input" type="number" step="0.05" value={strength} onChange={(event) => setStrength(event.target.value)} />
              </label>
              <label className="live-form-field">
                <span>license_status（建立時；之後用 license 端點）</span>
                <select
                  className="input"
                  value={licenseStatus}
                  onChange={(event) => setLicenseStatus(event.target.value)}
                  disabled={Boolean(editingId)}
                >
                  <option value="unverified">unverified</option>
                  <option value="verified">verified</option>
                  <option value="restricted">restricted</option>
                  <option value="rejected">rejected</option>
                </select>
              </label>
              <label className="live-form-field">
                <span>tags（逗號分隔）</span>
                <input className="input" value={tags} onChange={(event) => setTags(event.target.value)} />
              </label>
              <label className="live-form-field live-form-wide">
                <span>notes</span>
                <textarea className="editor-area" rows={2} value={notes} onChange={(event) => setNotes(event.target.value)} />
              </label>
            </div>
            <ActionRow>
              <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void submit()}>
                {busy ? '送出中…' : editingId ? '儲存變更（PATCH）' : '註冊模型（POST）'}
              </button>
              <button type="button" className="btn" onClick={() => setShowForm(false)}>
                取消
              </button>
              <span className="cell-sub">
                path 驗證錯誤（422 invalid_path／invalid_input）、同名或同路徑（409 model_conflict）、版本衝突（409 stale_version）皆顯示於下方。
              </span>
            </ActionRow>
          </div>
        )}

        {action.error && <ErrorBlock error={action.error} title="模型註冊操作失敗" />}
        {busy && <LoadingBlock label="後端處理中…" />}
        {res.loading && !res.data && (
          <div className="panel-body">
            <LoadingBlock label="讀取模型註冊中…" />
          </div>
        )}
        {res.error && (
          <div className="panel-body">
            <ErrorBlock error={res.error} onRetry={res.reload} title="讀取模型註冊失敗" />
          </div>
        )}
        {res.data && rows.length === 0 && (
          <EmptyState icon="❖" title="後端尚無註冊模型" description="點「註冊模型」登錄 checkpoint 或 LoRA metadata（不搬移檔案）。" />
        )}
        {rows.length > 0 && <Table columns={columns} rows={rows} rowKey={(row) => row.id} dense />}
        <div className="panel-body">
          <InfoNote tone="info">
            路徑限制在 <span className="mono">data_root</span> 內；註冊時後端會檢查檔案是否存在（
            <span className="mono">availability</span>）、大小 ≤ hash 上限時自動算 sha256。此頁不搬移或下載權重檔。
          </InfoNote>
          {detail && (
            <div className="result-box">
              <div className="inline-tags">
                <Badge tone="info">模型詳情（GET /library/models/{detail.id}）</Badge>
                <Badge tone={detail.kind === 'lora' ? 'p0launch' : 'p0mvp'}>{detail.kind}</Badge>
                <LicenseBadge status={detail.license_status} />
                <button type="button" className="btn btn-sm" onClick={() => setDetail(null)}>
                  關閉
                </button>
              </div>
              {!detail.availability && (
                <InfoNote tone="warn">
                  availability=false：後端在 data_root 下找不到 <span className="mono">{detail.path}</span>，此模型目前不可用（UI 不會假裝可用）。
                </InfoNote>
              )}
              <div className="kv-grid">
                <Kv k="name" v={detail.name} />
                <Kv k="path" v={detail.path} mono />
                <Kv k="availability" v={detail.availability ? 'true（檔案存在）' : 'false（檔案不存在）'} tone={detail.availability ? 'ok' : 'danger'} />
                <Kv k="base_model" v={detail.base_model ?? '—'} />
                <Kv k="trigger_word / strength" v={`${detail.trigger_word ?? '—'} / ${detail.recommended_strength ?? '—'}`} mono />
                <Kv k="sha256" v={detail.sha256 ?? '—'} mono />
                <Kv k="size_bytes" v={`${detail.size_bytes ?? '—'} (${formatBytes(detail.size_bytes)})`} mono />
                <Kv k="license" v={`${detail.license.status} · by ${detail.license.verified_by ?? '—'} @ ${formatTimestamp(detail.license.verified_at)}`} />
                <Kv k="license notes" v={detail.license.notes ?? '—'} />
                <Kv k="tags" v={detail.tags.join('、') || '—'} />
                <Kv k="version" v={`v${detail.version} · updated_by ${detail.updated_by ?? '—'}`} mono />
              </div>
              <JsonBlock value={detail} maxHeight={280} />
            </div>
          )}
        </div>
      </Panel>
    </>
  );
}

/* ── 資源上傳與 Library 資產庫 ─────────────────────────────── */

export function LibraryAssetsPanel() {
  const [notice, pushNotice] = useNotice();
  const action = useAction();
  const [kindFilter, setKindFilter] = useState('');
  const [licenseFilter, setLicenseFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [limit, setLimit] = useState(24);
  const [offset, setOffset] = useState(0);
  const res = useLiveResource(
    () =>
      api.listLibraryAssets({
        kind: kindFilter || undefined,
        license_status: licenseFilter || undefined,
        status: statusFilter || undefined,
        limit,
        offset,
      }),
    [kindFilter, licenseFilter, statusFilter, limit, offset],
  );

  const [showUpload, setShowUpload] = useState(false);
  const [filename, setFilename] = useState('');
  const [contentType, setContentType] = useState('');
  const [source, setSource] = useState('upload');
  const [episodeId, setEpisodeId] = useState('');
  const [tags, setTags] = useState('');
  const [notes, setNotes] = useState('');
  const [uploadData, setUploadData] = useState('');
  const [pickedName, setPickedName] = useState<string | null>(null);
  const [pickedSize, setPickedSize] = useState<number | null>(null);
  const [uploadResult, setUploadResult] = useState<LibraryAssetOut | null>(null);

  const [selectedAsset, setSelectedAsset] = useState<LibraryAssetOut | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<{ id: string; purge: boolean } | null>(null);
  const [licenseStatus, setLicenseStatus] = useState('unverified');
  const [licenseEvidence, setLicenseEvidence] = useState('');
  const [licenseNotes, setLicenseNotes] = useState('');
  const [licenseUseVersion, setLicenseUseVersion] = useState(true);
  const [licenseResult, setLicenseResult] = useState<LibraryLicenseUpdateResult | null>(null);

  const busy = action.pending;
  const page = res.data;
  const items = page?.items ?? [];

  const onPickFile = (file: File | null) => {
    if (!file) return;
    setPickedName(file.name);
    setPickedSize(file.size);
    setFilename(file.name);
    setContentType(file.type || '');
    if (file.size > UPLOAD_MAX_BYTES) {
      pushNotice(`檔案 ${file.name} 為 ${formatBytes(file.size)}，超過前端預設上限 ${formatBytes(UPLOAD_MAX_BYTES)}；後端會回 413 payload_too_large（可用 TELA_LIBRARY_UPLOAD_MAX_BYTES 調整）。`);
      setUploadData('');
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      setUploadData(String(reader.result ?? ''));
    };
    reader.onerror = () => {
      pushNotice('讀取檔案失敗（FileReader error）；請改用貼上 data URL 或較小檔案');
    };
    reader.readAsDataURL(file);
  };

  const submitUpload = async () => {
    if (!filename.trim()) {
      pushNotice('請輸入 filename 或選擇檔案');
      return;
    }
    const raw = uploadData.trim();
    if (!raw) {
      pushNotice('尚未取得 base64 內容：請選擇檔案（≤ 25 MiB）或貼上 data URL');
      return;
    }
    if (pickedSize !== null && pickedSize > UPLOAD_MAX_BYTES) {
      pushNotice('檔案超過大小上限，未送出');
      return;
    }
    const result = await action.run(() =>
      api.uploadLibraryAsset({
        filename: filename.trim(),
        content_type: contentType.trim() || null,
        data_base64: raw,
        source: source.trim() || 'upload',
        episode_id: episodeId.trim() || null,
        tags: parseCommaList(tags),
        notes: notes.trim() || null,
      }),
    );
    if (result) {
      setUploadResult(result);
      setSelectedAsset(result);
      setLicenseResult(null);
      pushNotice(
        `上傳完成：${result.id}（${result.kind}，${formatBytes(result.size_bytes)}，sha256 ${result.sha256.slice(0, 12)}…，${result.reused ? 'reused' : 'new'}）`,
      );
      res.reload();
    }
  };

  const openAsset = async (row: LibraryAssetOut) => {
    const result = await action.run(() => api.getLibraryAsset(row.id));
    if (result) {
      setSelectedAsset(result);
      setLicenseResult(null);
      setLicenseStatus(result.license_status);
      setLicenseNotes(result.license.notes ?? '');
    }
  };

  const removeAsset = async (assetId: string, purge: boolean) => {
    const result = await action.run(() => api.deleteLibraryAsset(assetId, { purge }));
    if (result) {
      pushNotice(
        `${purge ? '永久清除' : '軟刪除'} asset ${assetId}：deleted=${String(result.deleted)} purged=${String(result.purged)}${result.already_deleted ? '（已刪除過）' : ''}`,
      );
      setConfirmDelete(null);
      if (selectedAsset?.id === assetId) setSelectedAsset(null);
      res.reload();
    }
  };

  const submitLicense = async () => {
    if (!selectedAsset) return;
    if (licenseStatus === 'rejected' && !licenseNotes.trim()) {
      pushNotice('設為 rejected 時建議填寫 notes 說明原因');
    }
    const result = await action.run(() =>
      api.setLibraryAssetLicense(selectedAsset.id, {
        license_status: licenseStatus as 'unverified' | 'verified' | 'restricted' | 'rejected',
        evidence: licenseEvidence.trim() ? licenseEvidence.trim() : null,
        notes: licenseNotes.trim() || null,
        expected_version: licenseUseVersion ? selectedAsset.version : undefined,
      }),
    );
    if (result) {
      setLicenseResult(result);
      pushNotice(
        `已設定 license_status=${result.license_status}（verified_by ${result.verified_by ?? '—'}；synced ${result.synced.join('、') || '—'}）`,
      );
      if (result.asset) setSelectedAsset(result.asset);
      res.reload();
    }
  };

  const columns: Column<LibraryAssetOut>[] = [
    {
      key: 'file',
      header: '檔案 / id',
      render: (row) => (
        <div>
          <div className="cell-strong">{row.filename}</div>
          <div className="cell-sub mono">{row.id}</div>
        </div>
      ),
    },
    {
      key: 'kind',
      header: 'kind / size',
      render: (row) => (
        <div>
          <Badge tone="neutral">{row.kind}</Badge>
          <div className="cell-sub mono small">
            {formatBytes(row.size_bytes)} · {row.content_type}
          </div>
        </div>
      ),
    },
    {
      key: 'license',
      header: 'license_status',
      render: (row) => (
        <div>
          <LicenseBadge status={row.license_status} />
          <div className="cell-sub">{row.license.verified_by ?? '—'}</div>
        </div>
      ),
    },
    {
      key: 'meta',
      header: 'source / episode / tags',
      render: (row) => (
        <div className="cell-sub small">
          <div>
            {row.source ?? '—'} · {row.episode_id ?? '—'}
          </div>
          <div>{row.tags.length > 0 ? row.tags.map((tag) => `#${tag}`).join(' ') : '—'}</div>
        </div>
      ),
    },
    {
      key: 'created',
      header: 'created_at',
      render: (row) => <span className="mono small">{formatTimestamp(row.created_at)}</span>,
    },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (row) => (
        <div className="inline-btns">
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void openAsset(row)}>
            詳情／預覽
          </button>
          {confirmDelete && confirmDelete.id === row.id && !confirmDelete.purge ? (
            <button type="button" className="btn btn-sm btn-danger" disabled={busy} onClick={() => void removeAsset(row.id, false)}>
              確認軟刪除
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-sm"
              disabled={busy}
              onClick={() => setConfirmDelete({ id: row.id, purge: false })}
            >
              軟刪除
            </button>
          )}
        </div>
      ),
    },
  ];

  return (
    <>
      <NoticeBar notice={notice} />
      <Panel
        title="資源上傳與 Library 資產庫（POST /library/uploads；GET/DELETE /library/assets）"
        subtitle="上傳（JSON base64；可選檔案讀成 data URL，限制 25 MiB／檔案類型提示）、列表（kind／license_status／status 篩選、limit＋offset 分頁）、詳情、thumb／content blob 預覽（fetch + Authorization）、軟刪除與 admin purge=true（二次確認）。"
        padded={false}
        actions={
          <>
            <label className="live-form-field">
              <span>kind</span>
              <select
                className="input live-inline-input"
                value={kindFilter}
                onChange={(event) => {
                  setKindFilter(event.target.value);
                  setOffset(0);
                }}
              >
                <option value="">全部</option>
                <option value="image">image</option>
                <option value="audio">audio</option>
                <option value="video">video</option>
                <option value="text">text</option>
                <option value="other">other</option>
              </select>
            </label>
            <label className="live-form-field">
              <span>license</span>
              <select
                className="input live-inline-input"
                value={licenseFilter}
                onChange={(event) => {
                  setLicenseFilter(event.target.value);
                  setOffset(0);
                }}
              >
                <option value="">全部</option>
                <option value="unverified">unverified</option>
                <option value="verified">verified</option>
                <option value="restricted">restricted</option>
                <option value="rejected">rejected</option>
              </select>
            </label>
            <label className="live-form-field">
              <span>status</span>
              <select
                className="input live-inline-input"
                value={statusFilter}
                onChange={(event) => {
                  setStatusFilter(event.target.value);
                  setOffset(0);
                }}
              >
                <option value="">全部</option>
                <option value="active">active</option>
                <option value="archived">archived</option>
              </select>
            </label>
            <label className="live-form-field">
              <span>limit</span>
              <select
                className="input live-inline-input"
                value={limit}
                onChange={(event) => {
                  setLimit(Number(event.target.value));
                  setOffset(0);
                }}
              >
                {[12, 24, 50, 100].map((value) => (
                  <option key={value} value={value}>
                    {value}
                  </option>
                ))}
              </select>
            </label>
            <button type="button" className="btn btn-sm" onClick={res.reload} disabled={res.loading}>
              {res.loading ? '載入中…' : '重新整理'}
            </button>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setShowUpload((value) => !value)}>
              {showUpload ? '收合上傳' : '⬆ 上傳資產'}
            </button>
          </>
        }
      >
        {showUpload && (
          <div className="live-form-inline">
            <div className="cell-strong">上傳資源（POST /library/uploads；produce 或 admin scope；JSON base64）</div>
            <InfoNote tone="info">
              檔案會以 base64 JSON 送出（比原檔大約 33%）；預設上限 {formatBytes(UPLOAD_MAX_BYTES)}（後端可用{' '}
              <span className="mono">TELA_LIBRARY_UPLOAD_MAX_BYTES</span> 覆寫）。建議類型：圖片（png／jpg／jpeg／webp／gif）、音訊（wav／mp3／m4a／flac／ogg）、影片（mp4／mov／webm）、文字（txt／md／json／srt／ass／vtt／csv／edl／fcpxml）。大型權重檔請直接放到 data_root 並用「模型註冊」登錄路徑。
            </InfoNote>
            <div className="live-form-grid">
              <label className="live-form-field live-form-wide">
                <span>選擇檔案（FileReader → data URL；不自動上傳，按下方按鈕才送出）</span>
                <input
                  type="file"
                  className="input"
                  accept="image/*,audio/*,video/*,text/*,.txt,.md,.json,.srt,.ass,.vtt,.csv,.edl,.fcpxml,.xml"
                  onChange={(event) => onPickFile(event.target.files?.[0] ?? null)}
                />
              </label>
              <label className="live-form-field">
                <span>filename（必填）</span>
                <input className="input" value={filename} onChange={(event) => setFilename(event.target.value)} placeholder="ollie_ref.png" />
              </label>
              <label className="live-form-field">
                <span>content_type（選填，後端依副檔名推測）</span>
                <input className="input mono" value={contentType} onChange={(event) => setContentType(event.target.value)} placeholder="image/png" />
              </label>
              <label className="live-form-field">
                <span>source</span>
                <input className="input" value={source} onChange={(event) => setSource(event.target.value)} placeholder="upload" />
              </label>
              <label className="live-form-field">
                <span>episode_id（選填）</span>
                <input className="input mono" value={episodeId} onChange={(event) => setEpisodeId(event.target.value)} placeholder="EP07" />
              </label>
              <label className="live-form-field">
                <span>tags（逗號分隔）</span>
                <input className="input" value={tags} onChange={(event) => setTags(event.target.value)} />
              </label>
              <label className="live-form-field live-form-wide">
                <span>notes</span>
                <textarea className="editor-area" rows={2} value={notes} onChange={(event) => setNotes(event.target.value)} />
              </label>
              <label className="live-form-field live-form-wide">
                <span>data URL／base64（選檔後自動填入；也可直接貼上 data:image/png;base64,...）</span>
                <textarea
                  className="editor-area mono"
                  rows={3}
                  value={uploadData}
                  onChange={(event) => setUploadData(event.target.value)}
                  placeholder="data:text/plain;base64,SGVsbG8="
                />
              </label>
            </div>
            <div className="cell-sub">
              已選檔案：{pickedName ?? '（無）'}
              {pickedSize !== null ? ` · ${formatBytes(pickedSize)}` : ''}
              {pickedSize !== null && pickedSize > UPLOAD_MAX_BYTES ? '（超過上限）' : ''}
            </div>
            <ActionRow>
              <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void submitUpload()}>
                {busy ? '上傳中…' : '上傳（POST /library/uploads）'}
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setUploadData('');
                  setPickedName(null);
                  setPickedSize(null);
                }}
              >
                清除內容
              </button>
              <span className="cell-sub">413 payload_too_large、422 invalid_base64／invalid_input、403 scope 不足皆顯示於下方。</span>
            </ActionRow>
          </div>
        )}

        {uploadResult && (
          <div className="panel-body">
            <div className="result-box">
              <div className="inline-tags">
                <Badge tone={uploadResult.reused ? 'warn' : 'ok'}>
                  上傳結果 {uploadResult.reused ? '（reused：同 sha256＋檔名已存在）' : '（新資產）'}
                </Badge>
                <span className="mono small">{uploadResult.id}</span>
                <button type="button" className="btn btn-sm" onClick={() => setUploadResult(null)}>
                  關閉
                </button>
              </div>
              <div className="kv-grid">
                <Kv k="asset id" v={uploadResult.id} mono />
                <Kv k="kind" v={uploadResult.kind} />
                <Kv k="filename" v={uploadResult.filename} mono />
                <Kv k="sha256" v={<span className="mono small">{uploadResult.sha256}</span>} />
                <Kv k="size" v={`${uploadResult.size_bytes} B（${formatBytes(uploadResult.size_bytes)}）`} mono />
                <Kv k="content_type" v={uploadResult.content_type} mono />
                <Kv k="license_status" v={uploadResult.license_status} />
              </div>
            </div>
          </div>
        )}

        {action.error && <ErrorBlock error={action.error} title="Library asset 操作失敗" />}
        {busy && <LoadingBlock label="後端處理中…" />}
        {res.loading && !res.data && (
          <div className="panel-body">
            <LoadingBlock label="讀取 library assets 中…" />
          </div>
        )}
        {res.error && (
          <div className="panel-body">
            <ErrorBlock error={res.error} onRetry={res.reload} title="讀取 library assets 失敗" />
          </div>
        )}
        {page && items.length === 0 && (
          <EmptyState
            icon="❖"
            title={kindFilter || licenseFilter ? '此篩選條件沒有 library assets' : '後端尚無上傳資產'}
            description="調整 kind／license_status 篩選，或點右上「上傳資產」以 base64 JSON 上傳。"
          />
        )}
        {items.length > 0 && <Table columns={columns} rows={items} rowKey={(row) => row.id} dense activeRowKey={selectedAsset?.id} onRowClick={(row) => void openAsset(row)} />}
        <div className="panel-body">
          <ActionRow>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setOffset(Math.max(0, offset - limit))}
              disabled={res.loading || offset === 0}
            >
              上一頁（offset {Math.max(0, offset - limit)}）
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setOffset(page?.nextOffset ?? offset + limit)}
              disabled={res.loading || page?.nextOffset === null || page?.nextOffset === undefined}
            >
              下一頁（offset {page?.nextOffset ?? '—'}）
            </button>
            <span className="cell-sub mono">
              offset {offset} · limit {limit} · total {page?.total ?? '未知'}
              {page && !page.headersAvailable ? '（X-Total-Count 未 expose，總數未知；請走同源 proxy）' : ''}
            </span>
          </ActionRow>

          {selectedAsset && (
            <>
              <LibraryAssetPreview
                asset={selectedAsset}
                onClose={() => {
                  setSelectedAsset(null);
                  setLicenseResult(null);
                }}
              />
              <Panel
                title="License 驗證（POST /library/assets/{id}/license；produce 或 admin scope）"
                subtitle="設定 verified／restricted／rejected／unverified＋evidence／notes；verified_by／verified_at 由後端依 token principal 寫入。狀態同步 library_asset／library_model／audio_asset／delivery_artifact（回傳 synced）。"
                actions={
                  <button type="button" className="btn btn-sm" onClick={() => setConfirmDelete({ id: selectedAsset.id, purge: true })} disabled={busy}>
                    永久清除（purge=true，需 admin）
                  </button>
                }
              >
                <div className="live-form-grid">
                  <label className="live-form-field">
                    <span>license_status</span>
                    <select className="input" value={licenseStatus} onChange={(event) => setLicenseStatus(event.target.value)}>
                      <option value="unverified">unverified</option>
                      <option value="verified">verified</option>
                      <option value="restricted">restricted</option>
                      <option value="rejected">rejected</option>
                    </select>
                  </label>
                  <label className="live-form-field">
                    <span>expected_version（目前 v{selectedAsset.version}）</span>
                    <label className="live-form-field field-check">
                      <input
                        type="checkbox"
                        checked={licenseUseVersion}
                        onChange={(event) => setLicenseUseVersion(event.target.checked)}
                      />
                      <span>帶 expected_version（防競態；409 stale_version）</span>
                    </label>
                  </label>
                  <label className="live-form-field live-form-wide">
                    <span>evidence（文字；後端去敏後儲存，≤ 8000 字元）</span>
                    <textarea
                      className="editor-area"
                      rows={3}
                      value={licenseEvidence}
                      onChange={(event) => setLicenseEvidence(event.target.value)}
                      placeholder="例如：授權文件編號、合約連結或內部核准備註（不要填密鑰）"
                    />
                  </label>
                  <label className="live-form-field live-form-wide">
                    <span>notes</span>
                    <textarea className="editor-area" rows={2} value={licenseNotes} onChange={(event) => setLicenseNotes(event.target.value)} />
                  </label>
                </div>
                <ActionRow>
                  <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void submitLicense()}>
                    {busy ? '送出中…' : '更新 license（POST /library/assets/{id}/license）'}
                  </button>
                  <span className="cell-sub">未確認授權（unverified）的資產不可進入 delivered；rejected 會阻擋交付與套用。</span>
                </ActionRow>
                {licenseResult && (
                  <div className="result-box">
                    <div className="inline-tags">
                      <Badge tone="ok">license 更新完成</Badge>
                      <LicenseBadge status={licenseResult.license_status} />
                      <span className="mono small">verified_by {licenseResult.verified_by ?? '—'}</span>
                      <span className="mono small">synced：{licenseResult.synced.join('、') || '—'}</span>
                    </div>
                    {licenseResult.skipped.length > 0 && (
                      <div className="cell-sub">
                        skipped：{licenseResult.skipped.map((item) => `${item.table}（${item.reason}）`).join('、')}
                      </div>
                    )}
                    <JsonBlock value={licenseResult} maxHeight={220} />
                  </div>
                )}
                {confirmDelete && confirmDelete.id === selectedAsset.id && confirmDelete.purge && (
                  <InfoNote tone="danger">
                    <div className="inline-tags">
                      <strong>確定要永久清除檔案？</strong>
                      <span className="cell-sub">
                        DELETE /library/assets/{selectedAsset.id}?purge=true 只允許 admin scope；會刪除 data_root/library/uploads 下的 content-addressed 檔案（仍被引用時不刪）。此操作不可復原。
                      </span>
                      <button type="button" className="btn btn-sm btn-danger" disabled={busy} onClick={() => void removeAsset(selectedAsset.id, true)}>
                        確認永久清除
                      </button>
                      <button type="button" className="btn btn-sm" onClick={() => setConfirmDelete(null)}>
                        取消
                      </button>
                    </div>
                  </InfoNote>
                )}
              </Panel>
            </>
          )}
          <InfoNote tone="info">
            thumb／content 端點（<span className="mono">GET /library/assets/{'{id}'}/thumb</span>、<span className="mono">/content</span>）需要{' '}
            <span className="mono">Authorization: Bearer</span>；UI 以 fetch 取得 Blob 後建立{' '}
            <span className="mono">blob:</span> URL，token 不出現在 URL，切換／關閉時自動{' '}
            <span className="mono">revokeObjectURL</span>；失敗時顯示 SVG placeholder。
          </InfoNote>
        </div>
      </Panel>
    </>
  );
}
