import { useEffect, useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  Panel,
  Table,
  type Column,
} from '../../components/ui';
import { ErrorBlock, LoadingBlock } from '../../components/LiveStates';
import { Details, JsonBlock, Kv } from '../../components/LiveHelpers';
import { api, describeApiError } from '../../lib/api';
import type {
  BlindReviewAggregateOut,
  BlindReviewItemOut,
  BlindReviewNextOut,
  BlindReviewSessionOut,
  BlindReviewVoteChoice,
  BlindReviewVoteOut,
  BlindReviewVoteResultOut,
} from '../../lib/backendTypes';
import { createBlobUrl, revokeBlobUrl } from '../../lib/blobUrl';
import { formatTimestamp, truncateText } from '../../lib/format';
import { useAction, useLiveResource, usePrincipal } from '../../lib/useLive';
import { NoticeBar, useNotice } from '../../lib/useNotice';

const VOTE_BUTTONS: Array<{ choice: BlindReviewVoteChoice; label: string; tone: string }> = [
  { choice: 'a', label: 'A 較好', tone: 'btn-primary' },
  { choice: 'b', label: 'B 較好', tone: '' },
  { choice: 'tie', label: '平手（tie）', tone: '' },
  { choice: 'both_bad', label: '兩張都差（both_bad）', tone: '' },
  { choice: 'skip', label: '略過（skip）', tone: '' },
];

function parsePairLines(text: string): {
  pairs: Array<{ id: string; prompt: string; base_image: string; candidate_image: string }>;
  error: string | null;
} {
  const lines = text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  if (lines.length === 0) return { pairs: [], error: '至少需一行 pair' };
  const pairs: Array<{ id: string; prompt: string; base_image: string; candidate_image: string }> = [];
  for (let index = 0; index < lines.length; index += 1) {
    const parts = lines[index].split('|').map((part) => part.trim());
    if (parts.length < 2 || !parts[0] || !parts[1]) {
      return { pairs: [], error: `第 ${index + 1} 行格式需為 base_image | candidate_image | prompt` };
    }
    pairs.push({
      id: `pair_${String(index + 1).padStart(3, '0')}`,
      prompt: parts.slice(2).join(' | '),
      base_image: parts[0],
      candidate_image: parts[1],
    });
  }
  return { pairs, error: null };
}

function conclusionTone(conclusion: string): 'ok' | 'warn' | 'danger' | 'info' | 'neutral' {
  if (conclusion === 'candidate') return 'ok';
  if (conclusion === 'base') return 'danger';
  if (conclusion === 'tie') return 'warn';
  return 'neutral';
}

export function BlindReviewPanel() {
  const [notice, pushNotice] = useNotice();
  const principalState = usePrincipal();
  const { principal, isAdmin, hasScope, permissionUnknown } = principalState;
  const organizer = Boolean(principal) && (isAdmin || hasScope('train'));
  const reviewer = Boolean(principal) && hasScope('review') && !organizer;
  const organizerAvailable = permissionUnknown || organizer;
  const reviewerAvailable = permissionUnknown || reviewer;

  const [sessionIdInput, setSessionIdInput] = useState('');
  const [sessionId, setSessionId] = useState('');

  /* organizer state */
  const [showCreate, setShowCreate] = useState(false);
  const [title, setTitle] = useState('Ollie 盲審');
  const [jobId, setJobId] = useState('');
  const [skillId, setSkillId] = useState('');
  const [seriesId, setSeriesId] = useState('ollie');
  const [pairLines, setPairLines] = useState('');
  const [aggregate, setAggregate] = useState<BlindReviewAggregateOut | null>(null);
  const [includeUnblinded, setIncludeUnblinded] = useState(false);
  const [confirmClose, setConfirmClose] = useState(false);
  const createAction = useAction();
  const aggAction = useAction();
  const closeAction = useAction();

  const sessionRes = useLiveResource(
    () => (sessionId ? api.getBlindReview(sessionId) : Promise.resolve(null)),
    [sessionId],
    organizerAvailable && Boolean(sessionId),
  );

  /* reviewer state */
  const nextAction = useAction();
  const voteAction = useAction();
  const [nextResult, setNextResult] = useState<BlindReviewNextOut | null>(null);
  const [voteResult, setVoteResult] = useState<BlindReviewVoteResultOut | null>(null);
  const [votedItemId, setVotedItemId] = useState<string | null>(null);
  const [images, setImages] = useState<{
    a: string | null;
    b: string | null;
    loading: boolean;
    error: string | null;
  }>({ a: null, b: null, loading: false, error: null });

  const nextItem = nextResult?.item ?? null;
  useEffect(() => {
    if (!reviewerAvailable || !nextItem) {
      setImages({ a: null, b: null, loading: false, error: null });
      return;
    }
    let cancelled = false;
    let aUrl: string | null = null;
    let bUrl: string | null = null;
    setImages({ a: null, b: null, loading: true, error: null });
    Promise.all([
      api.fetchBlindReviewImage(nextItem.a_url),
      api.fetchBlindReviewImage(nextItem.b_url),
    ])
      .then(([a, b]) => {
        if (cancelled) return;
        aUrl = createBlobUrl(a.blob);
        bUrl = createBlobUrl(b.blob);
        setImages({
          a: aUrl,
          b: bUrl,
          loading: false,
          error: aUrl && bUrl ? null : '瀏覽器不支援 blob URL，無法預覽盲審圖片',
        });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setImages({
          a: null,
          b: null,
          loading: false,
          error: describeApiError(err).title,
        });
      });
    return () => {
      cancelled = true;
      revokeBlobUrl(aUrl);
      revokeBlobUrl(bUrl);
    };
  }, [reviewerAvailable, nextItem]);

  if (principalState.loading && !principal) {
    return (
      <Panel title="A/B 盲審（/training/blind-reviews）" subtitle="讀取目前 token 權限中…">
        <LoadingBlock label="讀取 token 權限中…" />
      </Panel>
    );
  }
  if (principalState.error && !principal && !permissionUnknown) {
    return (
      <Panel title="A/B 盲審（/training/blind-reviews）">
        <ErrorBlock
          error={principalState.error}
          onRetry={principalState.resource.reload}
          title="讀取 token 權限失敗"
        />
      </Panel>
    );
  }
  if (!organizerAvailable && !reviewerAvailable) {
    return (
      <Panel
        title="A/B 盲審（/training/blind-reviews）"
        subtitle="organizer 需要 train／admin scope；reviewer 需要 review scope（且不可同時持 train／admin，否則後端回 403 organizer_scopes_cannot_vote）。"
      >
        <InfoNote tone="warn">
          目前 token 沒有 train／admin（organizer）或 review（reviewer）scope；不呼叫盲審端點。請使用對應 scope 的 token。
        </InfoNote>
      </Panel>
    );
  }

  const createSession = async () => {
    if (!title.trim()) {
      pushNotice('盲審 title 為必填');
      return;
    }
    const parsed = parsePairLines(pairLines);
    if (parsed.error) {
      pushNotice(parsed.error);
      return;
    }
    const result = await createAction.run(() =>
      api.createBlindReview({
        title: title.trim(),
        job_id: jobId.trim() || null,
        skill_id: skillId.trim() || null,
        series_id: seriesId.trim() || null,
        pairs: parsed.pairs,
      }),
    );
    if (result) {
      pushNotice(
        `已建立盲審 session ${result.id}（${result.item_count} 對；status ${result.status}；mapping salt 不出回應）`,
      );
      setSessionId(result.id);
      setSessionIdInput(result.id);
      setAggregate(null);
      setShowCreate(false);
      setPairLines('');
    }
  };

  const loadSession = () => {
    const id = sessionIdInput.trim();
    if (!id) {
      pushNotice('請輸入 session_id');
      return;
    }
    setAggregate(null);
    setConfirmClose(false);
    setSessionId(id);
  };

  const closeSession = async () => {
    if (!sessionId) return;
    const result = await closeAction.run(() => api.closeBlindReview(sessionId));
    if (result) {
      pushNotice(
        `已關閉盲審 session ${result.session_id}（already_closed=${String(result.already_closed)}；closed_at ${formatTimestamp(result.closed_at)}）`,
      );
      setConfirmClose(false);
      sessionRes.reload();
    }
  };

  const runAggregate = async () => {
    if (!sessionId) return;
    const result = await aggAction.run(() => api.aggregateBlindReview(sessionId, includeUnblinded));
    if (result) {
      setAggregate(result);
      pushNotice(
        `aggregate ${result.session_id}：conclusion ${result.conclusion}，candidate_wins ${result.candidate_wins}／base_wins ${result.base_wins}／ties ${result.ties}（unblinded_excluded=${String(result.unblinded_excluded)}）`,
      );
    }
  };

  const reviewerLoadNext = async () => {
    const id = sessionIdInput.trim();
    if (!id) {
      pushNotice('請輸入 session_id');
      return;
    }
    setVoteResult(null);
    setVotedItemId(null);
    const result = await nextAction.run(() => api.nextBlindReviewItem(id));
    if (result) {
      setNextResult(result);
      pushNotice(
        result.done
          ? `session ${result.session_id} 已無未投票題目（answered ${result.progress.answered}/${result.progress.total}）`
          : `取得第 ${result.item?.number ?? '—'} 題（progress ${result.progress.answered}/${result.progress.total}）`,
      );
    }
  };

  const submitVote = async (choice: BlindReviewVoteChoice) => {
    if (!nextItem || !sessionIdInput.trim()) return;
    const result = await voteAction.run(() =>
      api.submitBlindReviewVote(sessionIdInput.trim(), { item_id: nextItem.id, vote: choice }),
    );
    if (result) {
      setVoteResult(result);
      setVotedItemId(result.item_id);
      pushNotice(
        `已記錄 vote=${result.vote}（updated=${String(result.updated)}；answered ${result.progress.answered}/${result.progress.total}，剩餘 ${result.progress.remaining}）`,
      );
    }
  };

  const itemColumns: Column<BlindReviewItemOut>[] = [
    {
      key: 'item',
      header: '# / pair',
      render: (item) => (
        <div>
          <div className="cell-strong mono">#{item.position + 1} · {item.pair_id}</div>
          <div className="cell-sub mono small">{item.id}</div>
        </div>
      ),
    },
    {
      key: 'prompt',
      header: 'prompt / 圖片',
      render: (item) => (
        <div>
          <div className="small">{truncateText(item.prompt || '—', 80)}</div>
          <div className="cell-sub mono small">base：{item.base_image}</div>
          <div className="cell-sub mono small">candidate：{item.candidate_image}</div>
        </div>
      ),
    },
    {
      key: 'mapping',
      header: 'A/B 映射（organizer）',
      render: (item) => (
        <div className="inline-tags">
          <Badge tone={item.a_is_candidate ? 'warn' : 'info'}>
            {item.a_is_candidate ? 'A 是 candidate' : 'A 是 base'}
          </Badge>
          <span className="cell-sub mono small">base {truncateText(item.base_sha256, 10)}</span>
          <span className="cell-sub mono small">cand {truncateText(item.candidate_sha256, 10)}</span>
        </div>
      ),
    },
  ];

  const voteColumns: Column<BlindReviewVoteOut>[] = [
    {
      key: 'item',
      header: 'item',
      render: (vote) => <span className="mono small">{vote.item_id}</span>,
    },
    {
      key: 'reviewer',
      header: 'reviewer',
      render: (vote) => (
        <div>
          <div className="small">{vote.reviewer ?? '—'}</div>
          <div className="cell-sub mono small">{vote.reviewer_id}</div>
        </div>
      ),
    },
    {
      key: 'vote',
      header: 'vote',
      render: (vote) => <Badge tone="neutral">{String(vote.vote)}</Badge>,
    },
    {
      key: 'at',
      header: '時間',
      render: (vote) => <span className="mono small">{formatTimestamp(vote.updated_at ?? vote.created_at)}</span>,
    },
  ];

  const aggregateItemColumns: Column<BlindReviewAggregateOut['per_item'][number]>[] = [
    {
      key: 'item',
      header: 'item / pair',
      render: (item) => (
        <div>
          <div className="cell-strong mono">{item.pair_id}</div>
          <div className="cell-sub mono small">{item.item_id}</div>
        </div>
      ),
    },
    {
      key: 'mapping',
      header: 'A 是 candidate？',
      render: (item) => <Badge tone={item.a_is_candidate ? 'warn' : 'info'}>{String(item.a_is_candidate)}</Badge>,
    },
    {
      key: 'counts',
      header: 'a / b / tie / both_bad / skip',
      render: (item) => (
        <span className="mono small">
          {item.counts.a} / {item.counts.b} / {item.counts.tie} / {item.counts.both_bad} / {item.counts.skip}
        </span>
      ),
    },
    {
      key: 'wins',
      header: 'candidate / base wins',
      render: (item) => (
        <span className="mono small">
          {item.candidate_wins} / {item.base_wins}
        </span>
      ),
    },
  ];

  const reviewerColumns: Column<BlindReviewAggregateOut['by_reviewer'][number]>[] = [
    {
      key: 'reviewer',
      header: 'reviewer',
      render: (item) => (
        <div>
          <div className="small">{item.reviewer ?? '—'}</div>
          <div className="cell-sub mono small">{item.reviewer_id}</div>
        </div>
      ),
    },
    { key: 'votes', header: 'votes', render: (item) => <span className="mono">{item.votes}</span> },
    {
      key: 'wins',
      header: 'candidate / base / tie',
      render: (item) => (
        <span className="mono small">
          {item.candidate_wins ?? '—'} / {item.base_wins ?? '—'} / {item.ties ?? '—'}
        </span>
      ),
    },
  ];

  const session: BlindReviewSessionOut | null = sessionRes.data;

  return (
    <div className="stack">
      <NoticeBar notice={notice} />
      {permissionUnknown && (
        <InfoNote tone="warn">
          無法讀取 GET /system/principal（HTTP 403；token 可能沒有 read scope）：目前權限未知，改為降級顯示 organizer／reviewer
          兩個介面，所有動作由後端 scope 強制（無權限時仍會回 403）。最小權限的 review-only token 可直接使用 reviewer 介面。
        </InfoNote>
      )}
      {organizerAvailable && (
        <>
          <InfoNote tone="info">
            {permissionUnknown
              ? 'Organizer 介面（權限未知；需要 train／admin，後端會強制）：可建立 session、查看含 A/B 映射的 organizer view、關閉與 aggregate。'
              : 'Organizer 模式（train／admin）：可建立 session、查看含 A/B 映射的 organizer view、關閉與 aggregate。持有 train／admin scope 的 token 不可投票（next／votes 會回 403 organizer_scopes_cannot_vote）；投票請使用僅有 review scope 的 token。'}
          </InfoNote>

          <Panel
            title="Organizer：盲審 session（POST/GET /training/blind-reviews、next／votes／close／aggregate／image）"
            subtitle="pairs 圖片限 data_root 內 PNG/JPEG/WebP；伺服器以隨機 salt 決定 A/B 隱藏順序，salt 不出回應。organizer view 含映射，請勿給 reviewer。"
            actions={
              <>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  onClick={() => setShowCreate((value) => !value)}
                >
                  {showCreate ? '收合表單' : '＋ 建立盲審 session'}
                </button>
              </>
            }
          >
            {showCreate && (
              <div className="live-form-inline">
                <div className="cell-strong">建立 session（POST /training/blind-reviews；train／admin）</div>
                <div className="live-form-grid">
                  <label className="live-form-field">
                    <span>title（必填）</span>
                    <input className="input" value={title} onChange={(event) => setTitle(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>job_id（選填）</span>
                    <input className="input mono" value={jobId} onChange={(event) => setJobId(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>skill_id（選填）</span>
                    <input className="input mono" value={skillId} onChange={(event) => setSkillId(event.target.value)} />
                  </label>
                  <label className="live-form-field">
                    <span>series_id（選填）</span>
                    <input className="input mono" value={seriesId} onChange={(event) => setSeriesId(event.target.value)} />
                  </label>
                  <label className="live-form-field live-form-wide">
                    <span>pairs（每行：base_image | candidate_image | prompt；data_root 相對路徑）</span>
                    <textarea
                      className="editor-area mono"
                      rows={4}
                      value={pairLines}
                      onChange={(event) => setPairLines(event.target.value)}
                      placeholder={'library/blind/base_1.png | library/blind/cand_1.png | Ollie 在沙灘\nlibrary/blind/base_2.png | library/blind/cand_2.png'}
                    />
                  </label>
                </div>
                <ActionRow>
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={createAction.pending}
                    onClick={() => void createSession()}
                  >
                    {createAction.pending ? '建立中…' : '建立 session（POST /training/blind-reviews）'}
                  </button>
                  <button type="button" className="btn" onClick={() => setShowCreate(false)}>
                    取消
                  </button>
                  <span className="cell-sub">1–64 對；同對或跨對重複圖片 bytes 會回 422。</span>
                </ActionRow>
                {createAction.error && <ErrorBlock error={createAction.error} title="建立盲審 session 失敗" />}
              </div>
            )}

            <div className="inline-tags">
              <label className="live-form-field">
                <span>session_id</span>
                <input
                  className="input live-inline-input mono"
                  value={sessionIdInput}
                  onChange={(event) => setSessionIdInput(event.target.value)}
                  placeholder="brs_..."
                />
              </label>
              <button type="button" className="btn btn-sm" onClick={loadSession}>
                載入 session（GET /training/blind-reviews/&#123;id&#125;）
              </button>
              <button
                type="button"
                className="btn btn-sm"
                disabled={sessionRes.loading || !sessionId}
                onClick={sessionRes.reload}
              >
                {sessionRes.loading ? '載入中…' : '重新整理 session'}
              </button>
            </div>
          </Panel>

          {sessionRes.loading && !session && <LoadingBlock label="讀取盲審 session…" />}
          {sessionRes.error && (
            <ErrorBlock error={sessionRes.error} onRetry={sessionRes.reload} title="讀取盲審 session 失敗" />
          )}
          {session && (
            <Panel
              title={`盲審 session ${session.id}（organizer view）`}
              subtitle={`${session.title} · status ${session.status} · items ${session.item_count} · reviewers ${session.reviewer_count}`}
              padded={false}
              actions={
                <>
                  <label className="inline-tags">
                    <input
                      type="checkbox"
                      checked={includeUnblinded}
                      onChange={(event) => setIncludeUnblinded(event.target.checked)}
                    />
                    <span className="small">include_unblinded</span>
                  </label>
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    disabled={aggAction.pending}
                    onClick={() => void runAggregate()}
                  >
                    {aggAction.pending ? '計算中…' : '計算 aggregate'}
                  </button>
                  {confirmClose ? (
                    <>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger"
                        disabled={closeAction.pending}
                        onClick={() => void closeSession()}
                      >
                        確認關閉
                      </button>
                      <button type="button" className="btn btn-sm" onClick={() => setConfirmClose(false)}>
                        取消
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={session.status === 'closed'}
                      onClick={() => setConfirmClose(true)}
                    >
                      關閉 session（close）
                    </button>
                  )}
                </>
              }
            >
              {aggAction.error && <ErrorBlock error={aggAction.error} title="盲審 aggregate 失敗" />}
              {closeAction.error && <ErrorBlock error={closeAction.error} title="關閉盲審 session 失敗" />}
              <div className="panel-body">
                <InfoNote tone="warn">{session.warning}</InfoNote>
                <div className="kv-grid">
                  <Kv k="id / status" v={`${session.id} · ${session.status}`} mono />
                  <Kv k="job / skill / series" v={`${session.job_id ?? '—'} / ${session.skill_id ?? '—'} / ${session.series_id ?? '—'}`} mono />
                  <Kv k="created_by / created_at" v={`${session.created_by ?? '—'} / ${formatTimestamp(session.created_at)}`} mono />
                  <Kv k="closed_by / closed_at" v={`${session.closed_by ?? '—'} / ${formatTimestamp(session.closed_at)}`} mono />
                  <Kv k="salt_present" v={String(session.salt_present)} mono />
                  <Kv k="reviewer_count" v={String(session.reviewer_count)} mono />
                </div>
              </div>
              <div className="panel-body">
                <div className="cell-strong">items（含 A/B 映射）</div>
              </div>
              {session.items.length === 0 ? (
                <EmptyState icon="✦" title="session 沒有 items" description="建立 session 時至少需一對圖片。" />
              ) : (
                <Table columns={itemColumns} rows={session.items} rowKey={(item) => item.id} dense />
              )}
              <div className="panel-body">
                <div className="cell-strong">votes（{session.votes.length} 筆）</div>
              </div>
              {session.votes.length === 0 ? (
                <EmptyState icon="✓" title="尚無投票" description="請以僅有 review scope 的 token 在 reviewer 介面投票。" />
              ) : (
                <Table columns={voteColumns} rows={session.votes} rowKey={(vote) => `${vote.item_id}:${vote.reviewer_id}`} dense />
              )}
              {aggregate && (
                <div className="panel-body">
                  <div className="result-box">
                    <div className="inline-tags">
                      <Badge tone="info">aggregate</Badge>
                      <Badge tone={conclusionTone(aggregate.conclusion)} dot>
                        conclusion：{aggregate.conclusion}
                      </Badge>
                      <Badge tone={aggregate.completed ? 'ok' : 'warn'}>completed={String(aggregate.completed)}</Badge>
                      {aggregate.unblinded_excluded && (
                        <Badge tone="warn">unblinded_excluded（{aggregate.unblinded_count} 票）</Badge>
                      )}
                      <button type="button" className="btn btn-sm" onClick={() => setAggregate(null)}>
                        關閉
                      </button>
                    </div>
                    <div className="kv-grid">
                      <Kv k="items_voted / items_total" v={`${aggregate.items_voted} / ${aggregate.items_total}`} mono />
                      <Kv k="votes_received / votes_total" v={`${aggregate.votes_received} / ${aggregate.votes_total}`} mono />
                      <Kv k="candidate_wins / base_wins / ties" v={`${aggregate.candidate_wins} / ${aggregate.base_wins} / ${aggregate.ties}`} mono />
                      <Kv k="candidate_win_rate / base_win_rate" v={`${aggregate.candidate_win_rate ?? 'null'} / ${aggregate.base_win_rate ?? 'null'}`} mono />
                      <Kv k="preference_score" v={aggregate.preference_score === null ? 'null' : String(aggregate.preference_score)} mono />
                      <Kv k="reviewer_count" v={String(aggregate.reviewer_count)} mono />
                      <Kv k="counts" v={JSON.stringify(aggregate.counts)} mono />
                      <Kv k="unblinded" v={`count ${aggregate.unblinded_count} · excluded ${String(aggregate.unblinded_excluded)} · include ${String(aggregate.include_unblinded)}`} mono />
                    </div>
                    {aggregate.unblinded_votes.length > 0 && (
                      <Details summary={`unblinded_votes（${aggregate.unblinded_votes.length}）`}>
                        <JsonBlock value={aggregate.unblinded_votes} maxHeight={160} />
                      </Details>
                    )}
                    <div className="cell-strong" style={{ marginTop: 8 }}>per_item</div>
                    <Table
                      columns={aggregateItemColumns}
                      rows={aggregate.per_item}
                      rowKey={(item) => item.item_id}
                      dense
                    />
                    {aggregate.by_reviewer.length > 0 && (
                      <>
                        <div className="cell-strong" style={{ marginTop: 8 }}>by_reviewer</div>
                        <Table
                          columns={reviewerColumns}
                          rows={aggregate.by_reviewer}
                          rowKey={(item) => item.reviewer_id}
                          dense
                        />
                      </>
                    )}
                    <Details summary="aggregate JSON">
                      <JsonBlock value={aggregate} maxHeight={220} />
                    </Details>
                  </div>
                </div>
              )}
            </Panel>
          )}
        </>
      )}
      {reviewerAvailable && (
        <>
          <InfoNote tone="info">
            {permissionUnknown
              ? 'Reviewer 介面（權限未知；需要 review scope，後端會強制；持 train／admin 會回 403 organizer_scopes_cannot_vote）：next 只回不透明 a_url／b_url 圖片（已去 metadata）。'
              : 'Reviewer 模式（僅 review scope）：next 只回不透明 a_url／b_url 圖片（已去 metadata）；看不到 base／candidate 路徑或 A/B 映射。organizer 介面已隱藏。'}
          </InfoNote>
          <Panel
            title="Reviewer：A/B 盲審（POST next／votes、GET image）"
            subtitle="點「取得下一題」載入 A／B 圖（fetch + Authorization → blob URL，token 不進 URL）；投票後可取得下一題，全部投完顯示 done。"
            actions={
              <div className="inline-tags">
                <label className="live-form-field">
                  <span>session_id</span>
                  <input
                    className="input live-inline-input mono"
                    value={sessionIdInput}
                    onChange={(event) => setSessionIdInput(event.target.value)}
                    placeholder="brs_..."
                  />
                </label>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={nextAction.pending}
                  onClick={() => void reviewerLoadNext()}
                >
                  {nextAction.pending ? '取得中…' : '取得下一題（POST next）'}
                </button>
              </div>
            }
          >
            {nextAction.error && <ErrorBlock error={nextAction.error} title="取得下一題失敗" />}
            {voteAction.error && <ErrorBlock error={voteAction.error} title="提交盲審投票失敗" />}
            {nextResult && (
              <div className="result-box">
                <div className="inline-tags">
                  <Badge tone="info">{nextResult.session_id}</Badge>
                  <Badge tone={nextResult.done ? 'ok' : 'neutral'}>
                    {nextResult.done ? 'done' : `第 ${nextResult.item?.number ?? '—'} 題`}
                  </Badge>
                  <Badge tone="neutral">
                    progress {nextResult.progress.answered}/{nextResult.progress.total}（剩餘 {nextResult.progress.remaining}）
                  </Badge>
                  <span className="small">{nextResult.title}</span>
                </div>
                {nextResult.done ? (
                  <EmptyState
                    icon="✓"
                    title="全部題目已投完（done=true）"
                    description="可關閉 session 由 organizer 計算 aggregate，或換另一個 reviewer token 繼續投票。"
                  />
                ) : (
                  nextItem && (
                    <>
                      {nextItem.prompt && <div className="cell-sub">prompt：{nextItem.prompt}</div>}
                      <div className="grid-2">
                        <div className="result-box">
                          <div className="cell-strong">圖 A</div>
                          {images.loading && <LoadingBlock label="載入圖 A／B…" />}
                          {images.error && <InfoNote tone="danger">{images.error}</InfoNote>}
                          {images.a ? (
                            <img
                              src={images.a}
                              alt="盲審圖 A"
                              style={{ maxWidth: '100%', borderRadius: 8, border: '1px solid var(--border)' }}
                            />
                          ) : (
                            !images.loading && <div className="muted">（尚未載入）</div>
                          )}
                          <div className="cell-sub mono small">a_url：{nextItem.a_url}</div>
                        </div>
                        <div className="result-box">
                          <div className="cell-strong">圖 B</div>
                          {images.b ? (
                            <img
                              src={images.b}
                              alt="盲審圖 B"
                              style={{ maxWidth: '100%', borderRadius: 8, border: '1px solid var(--border)' }}
                            />
                          ) : (
                            !images.loading && <div className="muted">（尚未載入）</div>
                          )}
                          <div className="cell-sub mono small">b_url：{nextItem.b_url}</div>
                        </div>
                      </div>
                      <ActionRow>
                        {VOTE_BUTTONS.map((option) => (
                          <button
                            key={option.choice}
                            type="button"
                            className={`btn btn-sm ${option.tone}`}
                            disabled={voteAction.pending || votedItemId === nextItem.id}
                            onClick={() => void submitVote(option.choice)}
                          >
                            {option.label}
                          </button>
                        ))}
                        <span className="cell-sub">
                          {votedItemId === nextItem.id ? '此題已記錄；請按上方「取得下一題」' : `item ${nextItem.id}`}
                        </span>
                      </ActionRow>
                      {voteResult && voteResult.item_id === nextItem.id && (
                        <InfoNote tone="ok">
                          已記錄 vote={voteResult.vote}（recorded={String(voteResult.recorded)}，updated={String(voteResult.updated)}，progress {voteResult.progress.answered}/{voteResult.progress.total}）
                        </InfoNote>
                      )}
                    </>
                  )
                )}
              </div>
            )}
          </Panel>
        </>
      )}
    </div>
  );
}
