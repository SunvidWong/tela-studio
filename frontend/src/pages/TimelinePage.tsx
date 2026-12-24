import { useEffect, useState } from 'react';
import {
  ActionRow,
  Badge,
  InfoNote,
  PageHeader,
  Panel,
  Progress,
  StateBadge,
  StatTile,
} from '../components/ui';
import { EP07_BEATS, EP07_CUT_CLIPS, EP07_TRACKS, EPISODE_SECONDS, FPS, SHOT_FRAMES } from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { BadgeTone, CutTrack } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveTimelinePage } from './live/LiveTimelinePage';

const TRACK_TONE: Record<CutTrack['kind'], BadgeTone> = {
  native: 'neutral',
  dialogue: 'info',
  music: 'p0launch',
  sfx: 'p1',
};

function fmtTimecode(sec: number): string {
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  const ms = Math.round((sec - Math.floor(sec)) * 1000);
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')},${String(ms).padStart(3, '0')}`;
}

export function TimelinePage(props: PageProps) {
  return api.mode === 'live' ? <LiveTimelinePage {...props} /> : <MockTimelinePage {...props} />;
}

function MockTimelinePage({ onNavigate }: PageProps) {
  const [clips, setClips] = useState(() => EP07_CUT_CLIPS.map((c) => ({ ...c })));
  const [tracks, setTracks] = useState(() => EP07_TRACKS.map((t) => ({ ...t })));
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [cutPreview, setCutPreview] = useState<{ boundary: number; progress: number } | null>(null);
  const [titleCard, setTitleCard] = useState(true);
  const [endCard, setEndCard] = useState(true);
  const [cutFrozen, setCutFrozen] = useState(false);
  const [mockPlayerPlaying, setMockPlayerPlaying] = useState(false);
  const [mockPlayerSec, setMockPlayerSec] = useState(0);
  const [notice, pushNotice] = useNotice();

  const clip = clips[selectedIdx];
  const nextClip = clips[(selectedIdx + 1) % clips.length];
  const totalDuration = clips.reduce((sum, c) => sum + c.durationSec, 0);
  const startOfSelected = clips.slice(0, selectedIdx).reduce((sum, c) => sum + c.durationSec, 0);
  const beats = EP07_BEATS.filter((b) => b.shotId === clip.shotId);

  useEffect(() => {
    if (!cutPreview) return;
    const id = window.setInterval(() => {
      setCutPreview((prev) => {
        if (!prev) return prev;
        const next = prev.progress + 2.5;
        return next >= 100 ? { ...prev, progress: 100 } : { ...prev, progress: next };
      });
    }, 100);
    return () => window.clearInterval(id);
  }, [cutPreview]);

  useEffect(() => {
    if (!cutPreview || cutPreview.progress < 100) return;
    const id = window.setTimeout(() => setCutPreview(null), 900);
    return () => window.clearTimeout(id);
  }, [cutPreview]);

  useEffect(() => {
    setMockPlayerPlaying(false);
    setMockPlayerSec(0);
  }, [selectedIdx]);

  useEffect(() => {
    if (!mockPlayerPlaying) return;
    const id = window.setInterval(() => {
      setMockPlayerSec((prev) => {
        const next = prev + 0.25;
        if (next >= clip.durationSec) {
          setMockPlayerPlaying(false);
          return clip.durationSec;
        }
        return next;
      });
    }, 250);
    return () => window.clearInterval(id);
  }, [mockPlayerPlaying, clip.durationSec]);

  const updateClip = (patch: Partial<typeof clip>) => {
    setClips((list) =>
      list.map((c, i) => {
        if (i !== selectedIdx) return c;
        const merged = { ...c, ...patch };
        const trimIn = Math.max(0, Math.min(SHOT_FRAMES - 24, merged.trimInFrames));
        const trimOut = Math.max(0, Math.min(SHOT_FRAMES - 24 - trimIn, merged.trimOutFrames));
        return { ...merged, trimInFrames: trimIn, trimOutFrames: trimOut, durationSec: +((SHOT_FRAMES - trimIn - trimOut) / FPS).toFixed(2) };
      }),
    );
  };

  const moveClip = (dir: -1 | 1) => {
    const target = selectedIdx + dir;
    if (target < 0 || target >= clips.length) return;
    setClips((list) => {
      const next = [...list];
      [next[selectedIdx], next[target]] = [next[target], next[selectedIdx]];
      return next;
    });
    setSelectedIdx(target);
    setCutFrozen(false);
    pushNotice(`已${dir < 0 ? '上移' : '下移'} ${clip.shotId}（排序變更 → 選片集需重新凍結；舊版保留）`);
  };

  const toggleTrack = (kind: CutTrack['kind'], field: 'muted' | 'ducking') => {
    setTracks((list) => list.map((t) => (t.kind === kind ? { ...t, [field]: !t[field] } : t)));
    const t = tracks.find((x) => x.kind === kind);
    if (t) pushNotice(`tracks[${kind}].${field} → ${String(!t[field])}（mock PATCH；ducking 以 dialogue lane 側鏈控制）`);
  };

  const previewCutpoint = () => {
    const boundary = (selectedIdx + 1) % clips.length;
    setCutPreview({ boundary, progress: 0 });
    pushNotice(`接點試播：${clip.shotId} 末 2s ＋ ${nextClip.shotId} 首 2s（共 4s，mock）`);
  };

  return (
    <div className="page">
      <PageHeader
        index={8}
        title="剪輯時間線"
        priorities={['P0-MVP']}
        subtitle={`EP07-cut v4 · 凍結選片集＋tracks[]（native／dialogue／music／sfx）· 排序、逐幀裁頭尾、硬切、短淡化、接點試播、片頭尾、ducking。`}
        actions={
          <>
            <button
              type="button"
              className={`btn ${cutFrozen ? '' : 'btn-primary'}`}
              onClick={() => {
                if (cutFrozen) {
                  pushNotice('已解除凍結（建立新 cut 草稿；v4 保留為歷史版本）');
                } else {
                  pushNotice('已凍結選片集：POST /cuts/EP07-cut-v4/approve（EP07-05 仍在重做，僅示範凍結流程）');
                }
                setCutFrozen((f) => !f);
              }}
            >
              {cutFrozen ? '解除凍結' : '凍結選片集'}
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已送出 POST /episodes/EP07/assemble：ffmpeg 依序處理，能複製就不重編碼；loudnorm -16 LUFS（mock）')}>
              拼接（assemble）
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已送出字幕任務：faster-whisper（CPU）以最終混音重對齊，輸出 SRT／ASS／燒錄版（mock）')}>
              產生字幕（SRT／ASS）
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('交付出包：EP07_full_subs.mp4、無字幕版、SRT／ASS、每段原始素材、單集審計報告（mock）')}>
              匯出成片
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('Resolve 精修包：FCPXML／EDL 匯出＋讀回驗證、relink 清單與 checksum → 推送本機 Resolve（mock）')}>
              匯出 Resolve 精修包
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />
      <InfoNote tone="info">
        mock 模式：此頁保留 mock.ts 展示（不發網路請求）；切換 VITE_API_MODE=live 後改走 /episodes/{'{ep}'}/cuts、/cuts/{'{id}'}/*、/episodes/{'{ep}'}/tracks、assemble／subtitles／dialogue-check／deliver、resolve-export、artifacts（見 LiveTimelinePage）。
      </InfoNote>

      <div className="stat-grid stat-grid-5">
        <StatTile label="選片集" value="EP07-cut v4" hint={cutFrozen ? '已凍結（唯一輸入）' : '未凍結（示範中）'} tone={cutFrozen ? 'ok' : 'warn'} icon="▬" />
        <StatTile label="片段" value={`${clips.length} 段`} hint="有序 render_id 清單；重做候選不會偷偷替換已選片段" tone="info" icon="#" />
        <StatTile label="總長" value={`${totalDuration.toFixed(2)}s`} hint={`原始 ${EPISODE_SECONDS}s；裁切後 ${(EPISODE_SECONDS - totalDuration).toFixed(2)}s`} tone="info" icon="⏱" />
        <StatTile label="音軌" value="4 lanes" hint="native／dialogue／music／sfx；sfx stale" tone="warn" icon="♪" onClick={() => pushNotice('sfx track v1 stale：請重對齊或替換（變更影響預覽）')} />
        <StatTile label="混音目標" value="-16 LUFS" hint="true peak ≤ -1.0 dBTP；ducking 側鏈（dialogue → music）" tone="ok" icon="◈" />
      </div>

      <Panel
        title="時間線（片段列）"
        subtitle="點選片段可選取；trim 以幀為單位（294 幀／段）；轉場僅硬切與短淡化，進階效果列 P1。"
        actions={
          <div className="inline-tags">
            <Badge tone={cutFrozen ? 'ok' : 'warn'}>{cutFrozen ? 'cut 已凍結' : 'cut 草稿'}</Badge>
            <Badge tone="neutral">字幕即時預覽（目標句黃色高亮）</Badge>
          </div>
        }
      >
        <div className="timeline-scroll">
          <div className="timeline-row">
            {titleCard && (
              <div className="timeline-card timeline-card-title" title="片頭模板：Colors Jingle（8s，ACE-Step 1.5）">
                <div className="timeline-card-inner">
                  <span className="mono">片頭</span>
                  <span className="cell-sub">jingle 8s</span>
                </div>
              </div>
            )}
            {clips.map((c, i) => (
              <button
                type="button"
                key={c.shotId}
                className={`timeline-clip ${i === selectedIdx ? 'is-active' : ''}`}
                style={{ flexGrow: c.durationSec }}
                onClick={() => setSelectedIdx(i)}
                aria-pressed={i === selectedIdx}
              >
                <div className="timeline-clip-thumb" style={{ background: `linear-gradient(135deg, ${c.colorA}, ${c.colorB})` }}>
                  <span className="clip-order">#{i + 1}</span>
                  {c.trimInFrames > 0 && <span className="clip-trim clip-trim-in">◀ {c.trimInFrames}f</span>}
                  {c.trimOutFrames > 0 && <span className="clip-trim clip-trim-out">{c.trimOutFrames}f ▶</span>}
                </div>
                <div className="timeline-clip-meta">
                  <span className="mono cell-strong">{c.shotId}</span>
                  <span className="cell-sub">{c.title}</span>
                  <span className="cell-sub mono">
                    {c.durationSec.toFixed(2)}s · {c.transition}
                  </span>
                  {(c.fadeInMs > 0 || c.fadeOutMs > 0) && (
                    <span className="cell-sub mono">
                      fade {c.fadeInMs}／{c.fadeOutMs}ms
                    </span>
                  )}
                </div>
                {i < clips.length - 1 && <span className={`clip-junction ${c.transition === '短淡化' ? 'is-fade' : ''}`} title={`接點：${c.transition}`} />}
              </button>
            ))}
            {endCard && (
              <div className="timeline-card timeline-card-end" title="片尾模板：5s，fade out">
                <div className="timeline-card-inner">
                  <span className="mono">片尾</span>
                  <span className="cell-sub">5s fade</span>
                </div>
              </div>
            )}
          </div>
        </div>

        <div className="cutpoint-bar">
          <button type="button" className="btn btn-sm" onClick={previewCutpoint}>
            ▶ 接點試播（{clip.shotId} 末 2s ＋ {nextClip.shotId} 首 2s）
          </button>
          {cutPreview && (
            <div className="cutpoint-progress">
              <Progress value={cutPreview.progress} tone="info" />
              <span className="mono small">
                {cutPreview.boundary === 0 ? clips[clips.length - 1].shotId : clips[cutPreview.boundary - 1].shotId} ▸ {clips[cutPreview.boundary].shotId} ·{' '}
                {cutPreview.progress >= 100 ? '試播完成' : `${((cutPreview.progress / 100) * 4).toFixed(1)}s / 4.0s`}
              </span>
            </div>
          )}
          <div className="inline-tags">
            <button type="button" className={`chip ${titleCard ? 'is-active' : ''}`} onClick={() => setTitleCard((v) => !v)}>
              片頭 jingle {titleCard ? '開' : '關'}
            </button>
            <button type="button" className={`chip ${endCard ? 'is-active' : ''}`} onClick={() => setEndCard((v) => !v)}>
              片尾 template {endCard ? '開' : '關'}
            </button>
          </div>
        </div>

        <div className="lane-board">
          {tracks.map((t) => (
            <div className="lane" key={t.kind}>
              <div className="lane-head">
                <Badge tone={TRACK_TONE[t.kind]}>{t.kind}</Badge>
                <span className="mono small">{t.assetId} · v{t.version}</span>
                <span className="cell-sub">
                  {t.gainDb > 0 ? `+${t.gainDb}` : t.gainDb} dB · {t.loudness}
                </span>
                <span className="lane-head-actions">
                  {t.kind === 'music' && (
                    <button type="button" className={`toggle toggle-sm ${t.ducking ? 'is-on' : ''}`} onClick={() => toggleTrack('music', 'ducking')} title="ducking 側鏈（dialogue → music）">
                      <span className="toggle-knob" />
                      ducking {t.ducking ? '開' : '關'}
                    </button>
                  )}
                  <button type="button" className={`btn btn-sm ${t.muted ? 'btn-danger' : ''}`} onClick={() => toggleTrack(t.kind, 'muted')}>
                    {t.muted ? 'muted' : 'on'}
                  </button>
                  <StateBadge state={t.state} />
                </span>
              </div>
              <div className={`lane-blocks ${t.muted ? 'is-muted' : ''}`}>
                {clips.map((c) => (
                  <div
                    key={c.shotId}
                    className={`lane-block lane-block-${t.kind} ${t.state === 'stale' ? 'is-stale' : ''} ${t.kind === 'music' && t.ducking ? 'is-ducked' : ''}`}
                    style={{ flexGrow: c.durationSec }}
                    title={`${c.shotId} · ${t.assetLabel} v${t.version}`}
                  >
                    <span className="lane-block-label">{t.kind === 'music' && t.ducking ? '〰 duck' : t.kind}</span>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
        <div className="panel-foot-note">
          各軌先各自 loudnorm，最終總混 -16 LUFS 並驗證 true peak；ducking 以 dialogue lane 側鏈控制；tracks 變更觸發 stale／409 與變更影響預覽。
        </div>
      </Panel>

      <div className="grid-2 grid-timeline">
        <Panel
          title={`片段屬性 · ${clip.shotId} ${clip.title}`}
          subtitle="逐幀裁頭尾、硬切／短淡化、接點試播、排序；所有變更保留舊版。"
          actions={<Badge tone="info">選取 #{selectedIdx + 1}／{clips.length}</Badge>}
        >
          <div className="kv-grid">
            <div className="kv">
              <span className="kv-key">片段長度</span>
              <span className="kv-val mono">{clip.durationSec.toFixed(2)}s（{(SHOT_FRAMES - clip.trimInFrames - clip.trimOutFrames)} 幀）</span>
            </div>
            <div className="kv">
              <span className="kv-key">時間線位置</span>
              <span className="kv-val mono">{fmtTimecode(startOfSelected)} → {fmtTimecode(startOfSelected + clip.durationSec)}</span>
            </div>
            <div className="kv">
              <span className="kv-key">裁頭（trim in）</span>
              <span className="kv-val">
                <button type="button" className="btn btn-sm" onClick={() => updateClip({ trimInFrames: clip.trimInFrames - 1 })}>
                  −1 幀
                </button>{' '}
                <span className="mono">{clip.trimInFrames} 幀</span>{' '}
                <button type="button" className="btn btn-sm" onClick={() => updateClip({ trimInFrames: clip.trimInFrames + 1 })}>
                  ＋1 幀
                </button>
              </span>
            </div>
            <div className="kv">
              <span className="kv-key">裁尾（trim out）</span>
              <span className="kv-val">
                <button type="button" className="btn btn-sm" onClick={() => updateClip({ trimOutFrames: clip.trimOutFrames - 1 })}>
                  −1 幀
                </button>{' '}
                <span className="mono">{clip.trimOutFrames} 幀</span>{' '}
                <button type="button" className="btn btn-sm" onClick={() => updateClip({ trimOutFrames: clip.trimOutFrames + 1 })}>
                  ＋1 幀
                </button>
              </span>
            </div>
            <div className="kv">
              <span className="kv-key">轉場</span>
              <span className="kv-val">
                <div className="inline-btns">
                  <button type="button" className={`btn btn-sm ${clip.transition === '硬切' ? 'btn-primary' : ''}`} onClick={() => updateClip({ transition: '硬切' })}>
                    硬切
                  </button>
                  <button type="button" className={`btn btn-sm ${clip.transition === '短淡化' ? 'btn-primary' : ''}`} onClick={() => updateClip({ transition: '短淡化' })}>
                    短淡化
                  </button>
                </div>
              </span>
            </div>
            <div className="kv">
              <span className="kv-key">淡化（in／out）</span>
              <span className="kv-val">
                <div className="inline-btns">
                  <button type="button" className={`btn btn-sm ${clip.fadeInMs > 0 ? 'btn-primary' : ''}`} onClick={() => updateClip({ fadeInMs: clip.fadeInMs > 0 ? 0 : 200 })}>
                    淡入 {clip.fadeInMs}ms
                  </button>
                  <button type="button" className={`btn btn-sm ${clip.fadeOutMs > 0 ? 'btn-primary' : ''}`} onClick={() => updateClip({ fadeOutMs: clip.fadeOutMs > 0 ? 0 : 200 })}>
                    淡出 {clip.fadeOutMs}ms
                  </button>
                </div>
              </span>
            </div>
          </div>
          <div className="result-box" data-mock-clip-player={clip.shotId}>
            <div className="inline-tags" style={{ justifyContent: 'space-between' }}>
              <span className="inline-tags">
                <Badge tone="info">cut 片段播放器（mock）</Badge>
                <span className="mono small">{clip.shotId}</span>
              </span>
              <span className="cell-sub mono small">
                片段 {(clip.trimInFrames / FPS).toFixed(2)}s →{' '}
                {((SHOT_FRAMES - clip.trimOutFrames) / FPS).toFixed(2)}s ·{' '}
                {clip.durationSec.toFixed(2)}s
              </span>
            </div>
            <div className="cutpoint-progress">
              <Progress
                value={clip.durationSec > 0 ? (mockPlayerSec / clip.durationSec) * 100 : 0}
                tone="info"
              />
              <span className="mono small">
                {mockPlayerSec.toFixed(2)}s / {clip.durationSec.toFixed(2)}s
              </span>
            </div>
            <ActionRow>
              <button
                type="button"
                className="btn btn-sm btn-primary"
                onClick={() => {
                  if (mockPlayerPlaying) {
                    setMockPlayerPlaying(false);
                    return;
                  }
                  if (mockPlayerSec >= clip.durationSec - 0.01) setMockPlayerSec(0);
                  setMockPlayerPlaying(true);
                }}
              >
                {mockPlayerPlaying ? '暫停片段（mock）' : '▶ 播放片段（mock）'}
              </button>
              <span className="cell-sub">
                mock 模式僅模擬播放進度；Live 模式以{' '}
                <span className="mono">GET /assets/&#123;render_id&#125;/content</span> 的 blob URL
                在 trim 時間窗內播放真實片段。
              </span>
            </ActionRow>
          </div>
          <ActionRow>
            <button type="button" className="btn btn-sm" onClick={() => moveClip(-1)} disabled={selectedIdx === 0}>
              ↑ 上移
            </button>
            <button type="button" className="btn btn-sm" onClick={() => moveClip(1)} disabled={selectedIdx === clips.length - 1}>
              ↓ 下移
            </button>
            <button type="button" className="btn btn-sm" onClick={previewCutpoint}>
              接點試播
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                setClips(EP07_CUT_CLIPS.map((c) => ({ ...c })));
                setSelectedIdx(0);
                pushNotice('已還原時間線為 EP07-cut v4 凍結內容（mock；草稿變更已丟棄）');
              }}
            >
              還原凍結版
            </button>
            <button type="button" className="btn btn-sm" onClick={() => onNavigate('episode')}>
              回集數詳情 →
            </button>
          </ActionRow>
          <InfoNote tone="warn">
            裁切、排序、轉場或音軌變更都會讓已凍結的 cut 與 Q3 簽核失效；請先看「變更影響預覽」，確認後只重跑必要步驟。
          </InfoNote>
        </Panel>

        <Panel
          title="字幕即時預覽（目標句黃色高亮）"
          subtitle={`${clip.shotId} · 字幕以最終混音 Whisper 重對齊；文字永遠用劇本英文原文；繁中釋義可另欄。`}
          actions={<Badge tone="neutral">SRT／ASS／燒錄（安全區：16:9）</Badge>}
        >
          <div className="subtitle-list">
            {beats.map((b, i) => {
              const start = startOfSelected + (b.startFrame - clip.trimInFrames) / FPS;
              const end = Math.min(startOfSelected + clip.durationSec, startOfSelected + (b.endFrame - clip.trimInFrames) / FPS);
              return (
                <div className="subtitle-line" key={b.id}>
                  <div className="subtitle-time mono">
                    {fmtTimecode(Math.max(startOfSelected, start))} → {fmtTimecode(Math.max(startOfSelected + 0.2, end))}
                  </div>
                  <div className="subtitle-text">
                    <span className={b.isTarget ? 'sub-target' : ''}>{b.lineEn}</span>
                    <span className="cell-sub">{b.glossZh}（不送配音）</span>
                  </div>
                  <Badge tone={b.isTarget ? 'warn' : 'neutral'}>{b.isTarget ? '目標句' : `第 ${i + 1} 拍`}</Badge>
                </div>
              );
            })}
          </div>
          <div className="list-divider" />
          <h3 className="section-title">台詞核對（Whisper 標疑點，不自動判退）</h3>
          <div className="check-row">
            <Badge tone="ok">通過 19／20 句</Badge>
            <span className="check-label">EP07-04 第 2 句 “It's blue!” 尾音偏低 → 標疑點</span>
            <button type="button" className="btn btn-sm" onClick={() => pushNotice('已加入人聽抽樣清單：EP07-04 第 2 句（mock）')}>
              加入人聽
            </button>
          </div>
          <div className="check-row">
            <Badge tone="warn">漂移檢查</Badge>
            <span className="check-label">字幕漂移：0 句超過 ±2 幀（以剪輯後時間重算，避免字幕漂移）</span>
          </div>
          <ActionRow>
            <button type="button" className="btn btn-sm" onClick={() => pushNotice('已下載 SRT（mock，不產生真實檔案）')}>
              下載 SRT
            </button>
            <button type="button" className="btn btn-sm" onClick={() => pushNotice('已下載 ASS 燒錄版設定（mock）')}>
              下載 ASS
            </button>
            <button type="button" className="btn btn-sm" onClick={() => onNavigate('review')}>
              前往 Q3 成片審核 →
            </button>
          </ActionRow>
        </Panel>
      </div>
    </div>
  );
}
