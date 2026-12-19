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
  Thumb,
  type Column,
} from '../components/ui';
import { EP07_CUT_CLIPS, EP07_SHOTS, EP07_TRACKS, EPISODE_SECONDS, SHOT_FRAMES, SHOT_SECONDS } from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { CutTrack, Shot } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveEpisodeDetailPage } from './live/LiveEpisodeDetailPage';

const SHOT_PALETTE: [string, string][] = [
  ['#f6c453', '#f08a5d'],
  ['#7ec8e3', '#2f6f9f'],
  ['#f08a8a', '#b83b5e'],
  ['#9ad0a0', '#3d7a55'],
  ['#f2d16b', '#c48f2c'],
  ['#e98a6b', '#8f3d2b'],
  ['#8fb8e8', '#325a8f'],
  ['#d7b0e8', '#6d3f8f'],
  ['#f6c453', '#3d7a55'],
];

const VIDEO_LABEL: Record<Shot['video'], string> = {
  ready: '影片就緒',
  rendering: '渲染中',
  rejected: '影片退回',
  stale: '影片 stale',
  pending: '待生成',
};

const REVIEW_LABEL: Record<Shot['review'], string> = {
  approved: '審核通過',
  in_review: '待審中',
  rejected: '已退回',
  retake: '重做中',
  parked: '擱置 parked',
  stale: '判定 stale',
};

export function EpisodeDetailPage(props: PageProps) {
  return api.mode === 'live' ? <LiveEpisodeDetailPage {...props} /> : <MockEpisodeDetailPage {...props} />;
}

function MockEpisodeDetailPage({ onNavigate }: PageProps) {
  const [selectedId, setSelectedId] = useState('EP07-03');
  const [tracks, setTracks] = useState<CutTrack[]>(EP07_TRACKS.map((t) => ({ ...t })));
  const [impactOpen, setImpactOpen] = useState(false);
  const [notice, pushNotice] = useNotice();

  const selected = EP07_SHOTS.find((s) => s.id === selectedId) ?? EP07_SHOTS[0];
  const approvedCount = EP07_SHOTS.filter((s) => s.review === 'approved').length;
  const inReviewCount = EP07_SHOTS.filter((s) => s.review === 'in_review').length;
  const retakeCount = EP07_SHOTS.filter((s) => s.review === 'retake').length;
  const staleCount = EP07_SHOTS.filter((s) => s.review === 'stale').length;

  const toggleTrack = (kind: CutTrack['kind'], field: 'muted' | 'ducking') => {
    setTracks((list) => list.map((t) => (t.kind === kind ? { ...t, [field]: !t[field] } : t)));
    const t = tracks.find((x) => x.kind === kind);
    if (t) pushNotice(`tracks[${kind}].${field} → ${String(!t[field])}（mock PATCH /episodes/EP07/tracks；變更會觸發 stale／409 與變更影響預覽）`);
  };

  const trackColumns: Column<CutTrack>[] = [
    {
      key: 'kind',
      header: 'track',
      render: (t) => (
        <div className="inline-tags">
          <Badge tone={t.kind === 'music' ? 'p0launch' : t.kind === 'dialogue' ? 'info' : t.kind === 'sfx' ? 'p1' : 'neutral'}>{t.kind}</Badge>
          <span className="cell-sub">{t.label}</span>
        </div>
      ),
    },
    {
      key: 'asset',
      header: 'asset_id／version',
      render: (t) => (
        <div>
          <div className="mono">{t.assetId}</div>
          <div className="cell-sub">
            {t.assetLabel} · v{t.version}
          </div>
        </div>
      ),
    },
    { key: 'gain', header: 'gain', align: 'right', render: (t) => <span className="mono">{t.gainDb > 0 ? `+${t.gainDb}` : t.gainDb} dB</span> },
    {
      key: 'ducking',
      header: 'ducking（dialogue 側鏈）',
      render: (t) =>
        t.kind === 'music' ? (
          <button type="button" className={`toggle ${t.ducking ? 'is-on' : ''}`} onClick={() => toggleTrack(t.kind, 'ducking')} aria-pressed={t.ducking}>
            <span className="toggle-knob" />
            {t.ducking ? '啟用' : '關閉'}
          </button>
        ) : (
          <span className="muted">—</span>
        ),
    },
    {
      key: 'mute',
      header: 'mute',
      render: (t) => (
        <button type="button" className={`btn btn-sm ${t.muted ? 'btn-danger' : ''}`} onClick={() => toggleTrack(t.kind, 'muted')}>
          {t.muted ? '已靜音' : '播放'}
        </button>
      ),
    },
    { key: 'state', header: '狀態', render: (t) => <StateBadge state={t.state} /> },
    { key: 'loud', header: 'loudnorm', render: (t) => <span className="mono small">{t.loudness}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (t) => (
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => {
            setTracks((list) => list.map((x) => (x.kind === t.kind ? { ...x, state: 'ready', version: x.version + 1 } : x)));
            pushNotice(`已替換 tracks[${t.kind}] 並重對齊（mock；新版本 v${t.version + 1}，舊版保留）`);
          }}
        >
          換音軌
        </button>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={4}
        title="集數詳情 · EP07 Colors All Around"
        priorities={['P0-MVP']}
        subtitle={`9 段 × ${SHOT_FRAMES} 幀 @ 24fps = ${SHOT_SECONDS}s／段（一集 ${EPISODE_SECONDS}s）· 分鏡 × 首幀／影片／提示詞／審核狀態並排`}
        actions={
          <>
            <button
              type="button"
              className="btn"
              onClick={() => pushNotice(`已提交單段重做：${selected.id}（換種子，重做優先插隊，最多 2 次；不做自動放行）`)}
            >
              單段重做
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('prompts')}>
              改提示詞 →
            </button>
            <button type="button" className="btn" onClick={() => pushNotice(`已觸發更換首幀：${selected.id} → 對應影片與已送判定將作廢（stale／409）`)}>
              換首幀
            </button>
            <button type="button" className="btn" onClick={() => setImpactOpen((v) => !v)}>
              變更影響預覽
            </button>
            <button type="button" className="btn btn-primary" onClick={() => pushNotice('已呼叫 POST /episodes/EP07/assemble：拼接與 loudnorm（mock，背景執行）')}>
              拼接
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('交付被阻擋：EP07-05 重做中、tracks[sfx] stale、Q3 未通過（mock 409）')}>
              交付
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <div className="stat-grid stat-grid-5">
        <StatTile label="總段數" value="9 段" hint="每段 12.25s · 294 幀 @24fps" tone="info" icon="#" />
        <StatTile label="審核通過" value={`${approvedCount} 段`} hint="選片集可引用（舊版永不覆蓋）" tone="ok" icon="✓" />
        <StatTile label="待審中" value={`${inReviewCount} 段`} hint="EP07-03 v4（Q2；VLM 影子 unsure）" tone="warn" icon="◷" onClick={() => onNavigate('review')} />
        <StatTile label="重做中" value={`${retakeCount} 段`} hint="EP07-05：審核退回 → 換種子（第 1/2 次）" tone="warn" icon="↻" />
        <StatTile label="作廢 stale" value={`${staleCount} 段`} hint="EP07-08：首幀替換 → 影片與判定失效" tone="danger" icon="⊘" />
      </div>

      {impactOpen && (
        <Panel
          title="變更影響預覽（POST /cuts/{'{id}'}/impact）"
          subtitle="換首幀、換片段或換音軌（music／dub）前列出受影響的影片、字幕、混音與成片；確認後只重跑必要步驟，舊版仍可播放。"
          actions={
            <button type="button" className="btn btn-sm" onClick={() => setImpactOpen(false)}>
              收合
            </button>
          }
        >
          <div className="impact-grid">
            <div className="impact-card">
              <div className="impact-title">
                <Badge tone="warn">換首幀</Badge> EP07-08
              </div>
              <ul className="plain-list">
                <li>作廢影片 v1 與已送 Q2 判定（標 stale；舊檔改名保留，不刪除）</li>
                <li>重跑：首幀 → 影片 → Q1／Q1a → Q2；其餘 8 段不重算</li>
                <li>字幕：EP07-08 的 2 句時間戳以最終混音重對齊</li>
                <li>成片：EP07-cut v4 需重新拼接（約 +4 分 20 秒 GPU）</li>
              </ul>
            </div>
            <div className="impact-card">
              <div className="impact-title">
                <Badge tone="p0launch">換音軌</Badge> tracks[music] v2 → v3
              </div>
              <ul className="plain-list">
                <li>重混 music／sfx 並重跑 loudnorm（-16 LUFS、true peak ≤ -1.0 dBTP）</li>
                <li>ducking 以 dialogue lane 側鏈重新計算</li>
                <li>字幕以最終混音 Whisper 重對齊；Q3 簽核失效（409）</li>
                <li>其他軌 native／dialogue 不重算</li>
              </ul>
            </div>
            <div className="impact-card">
              <div className="impact-title">
                <Badge tone="danger">目前 stale／阻擋</Badge>
              </div>
              <ul className="plain-list">
                <li>tracks[sfx]（ast_sfx_07 v1）：早於剪輯變更，需重對齊</li>
                <li>EP07-05：首幀被退回，影片 v2 作廢、重做佇列中</li>
                <li>交付前置：Q3 通過、license_status 確認、所有 tracks ready</li>
              </ul>
            </div>
          </div>
          <ActionRow>
            <button type="button" className="btn btn-primary" onClick={() => pushNotice('已確認變更影響並排入必要步驟（mock：只重跑受影響的影片／字幕／混音）')}>
              確認並只重跑必要步驟
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已取消變更影響預覽（未送出任何變更）')}>
              取消
            </button>
          </ActionRow>
        </Panel>
      )}

      <Panel
        title="分鏡 × 首幀／影片／提示詞／審核狀態"
        subtitle="點選段落可選取（右側操作與提示詞工坊會以選取段為對象）；換首幀、換片段或換音軌前列「變更影響預覽」。"
        padded={false}
      >
        <div className="shot-grid">
          {EP07_SHOTS.map((s, i) => {
            const [a, b] = SHOT_PALETTE[i];
            const active = s.id === selectedId;
            return (
              <button
                type="button"
                key={s.id}
                className={`shot-card ${active ? 'is-active' : ''}`}
                onClick={() => setSelectedId(s.id)}
                aria-pressed={active}
              >
                <Thumb
                  colorA={a}
                  colorB={b}
                  label={s.id}
                  sub={`${s.title} · 294 幀 / 12.25s`}
                  badge={s.review === 'in_review' ? '待審中' : undefined}
                />
                <div className="shot-body">
                  <div className="shot-line-en">“{s.lineEn}”</div>
                  <div className="cell-sub">{s.glossZh}</div>
                  <div className="shot-tags">
                    <StateBadge state={s.firstFrame} label={s.firstFrame === 'ready' ? '首幀就緒' : s.firstFrame === 'rejected' ? '首幀退回' : '缺首幀'} />
                    <StateBadge state={s.video} label={VIDEO_LABEL[s.video]} />
                    <StateBadge state={s.review} label={REVIEW_LABEL[s.review]} />
                  </div>
                  <div className="shot-meta mono">
                    <span>prompt v{s.promptVersion}</span>
                    <span>seed {s.seed}</span>
                    <span>render v{s.version}</span>
                  </div>
                  <div className="shot-meta cell-sub">{s.vramNote}</div>
                </div>
              </button>
            );
          })}
        </div>
        <div className="panel-foot-note">
          已選取：<span className="mono">{selected.id}</span> {selected.title}｜角色：{selected.characters.join('、')}｜{selected.actionZh}｜審核：{REVIEW_LABEL[selected.review]}
        </div>
      </Panel>

      <Panel
        title="選片集與 tracks[]（episode_cut）"
        subtitle="凍結的選片集為唯一輸入；tracks[]（native／dialogue／music／sfx）各帶 asset_id＋version；音軌變更觸發 stale／409 與變更影響預覽。"
        actions={
          <div className="inline-tags">
            <Badge tone="warn">EP07-cut v4 · 未凍結（EP07-05 重做中）</Badge>
            <Badge tone="neutral">9 段有序 · 總長 {EP07_CUT_CLIPS.reduce((sum, c) => sum + c.durationSec, 0).toFixed(2)}s</Badge>
          </div>
        }
        padded={false}
      >
        <Table columns={trackColumns} rows={tracks} rowKey={(t) => t.kind} dense />
        <div className="cut-strip">
          {EP07_CUT_CLIPS.map((c, i) => (
            <div className="cut-strip-clip" key={c.shotId} style={{ flexGrow: c.durationSec }}>
              <div className="cut-strip-thumb" style={{ background: `linear-gradient(135deg, ${c.colorA}, ${c.colorB})` }} />
              <div className="cut-strip-meta">
                <span className="mono">{`#${i + 1} ${c.shotId}`}</span>
                <span className="cell-sub">
                  {c.durationSec.toFixed(2)}s · {c.transition}
                </span>
              </div>
            </div>
          ))}
        </div>
        <div className="panel-foot-note">
          每條音軌先各自 loudnorm，總混 -16 LUFS、true peak 驗證；ducking 以 dialogue lane 側鏈控制。目前狀態：native ready v3／dialogue ready v2／music ready v2（ducking）／sfx stale v1。
        </div>
      </Panel>

      <Panel title="集數階段與下一步" subtitle="狀態機：cut_frozen → assembled → subtitled → final_review → delivered">
        <div className="next-steps">
          <div className="next-step">
            <span className="step-num">1</span>
            <div>
              <div className="cell-strong">處理 EP07-05 重做（job_5523 v3）</div>
              <div className="cell-sub">退回原因：角色外觀不符（Stella 五角外型）→ 換種子重做第 1/2 次；第 2 次仍退回 → 改提示詞／換首幀／parked 待裁決。</div>
              <Progress value={0} tone="warn" label="排隊中 · 優先級 9（重做優先插隊）" />
            </div>
          </div>
          <div className="next-step">
            <span className="step-num">2</span>
            <div>
              <div className="cell-strong">完成 EP07-03 Q2 人工審核</div>
              <div className="cell-sub">Q1a 音訊檢查全部通過；VLM 影子預審 unsure（信心 0.62）；至審核中心以鍵盤 J/K/P/F/U 判定。</div>
            </div>
          </div>
          <div className="next-step">
            <span className="step-num">3</span>
            <div>
              <div className="cell-strong">凍結選片集 → 拼接 → 字幕 → Q3 → 交付</div>
              <div className="cell-sub">交付：EP07_full_subs.mp4、無字幕版、SRT／ASS、每段原始素材、單集審計報告、Resolve 精修包（FCPXML／EDL＋讀回驗證）。</div>
            </div>
          </div>
        </div>
        <ActionRow>
          <button type="button" className="btn" onClick={() => onNavigate('review')}>
            審核中心 → EP07-03 待審 →
          </button>
          <button type="button" className="btn" onClick={() => onNavigate('timeline')}>
            剪輯時間線 →
          </button>
          <button type="button" className="btn" onClick={() => pushNotice('AI 影子預審紀錄：EP07-03 v4 以 qwen3-vl:8b 抽幀 7 張，verdict=unsure，已寫入 review 紀錄（mock）')}>
            重跑 VLM 影子預審
          </button>
        </ActionRow>
        <InfoNote tone="warn">
          變更影響提醒：若 EP07-05 重新生成後又改首幀，對應影片、Q1／Q1a／Q2 判定與 Q3 簽核都會失效；其餘 8 段不重算。
        </InfoNote>
      </Panel>
    </div>
  );
}
