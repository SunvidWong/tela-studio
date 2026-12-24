import { useState } from 'react';
import {
  ActionRow,
  Badge,
  InfoNote,
  PageHeader,
  Panel,
  StageBar,
  StateBadge,
  Table,
  Tabs,
  type Column,
} from '../components/ui';
import { AUDIO_POLICY_META, EPISODE_STAGE_LABELS, SERIES_LIST, stageProgress } from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { AudioPolicy, EpisodeSummary, Series } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveSeriesPage } from './live/LiveSeriesPage';

export function SeriesPage(props: PageProps) {
  return api.mode === 'live' ? <LiveSeriesPage {...props} /> : <MockSeriesPage {...props} />;
}

function MockSeriesPage({ onNavigate }: PageProps) {
  const [seriesId, setSeriesId] = useState(SERIES_LIST[0].id);
  const [policyOverride, setPolicyOverride] = useState<Record<string, AudioPolicy>>({});
  const [notice, pushNotice] = useNotice();

  const series: Series = SERIES_LIST.find((s) => s.id === seriesId) ?? SERIES_LIST[0];
  const currentPolicy: AudioPolicy = policyOverride[series.id] ?? series.audioPolicy;

  const episodeColumns: Column<EpisodeSummary>[] = [
    {
      key: 'ep',
      header: '集數',
      render: (e) => (
        <div>
          <div className="cell-strong">
            <span className="mono">{e.code}</span> {e.title}
          </div>
          <div className="cell-sub">更新於 {e.updatedAt}</div>
        </div>
      ),
    },
    {
      key: 'status',
      header: '目前狀態',
      render: (e) => {
        const toneState = e.stages.every((s) => s.state === 'done')
          ? 'done'
          : e.stages.some((s) => s.state === 'blocked')
            ? 'blocked'
            : e.stages.some((s) => s.state === 'active')
              ? 'in_review'
              : 'pending';
        return <StateBadge state={toneState} label={e.status} />;
      },
    },
    {
      key: 'stages',
      header: '10 階段進度',
      width: '320px',
      render: (e) => (
        <div>
          <StageBar stages={e.stages} />
          <div className="cell-sub">
            已完成 {e.stages.filter((s) => s.state === 'done').length} / {e.stages.length}（{stageProgress(e.stages)}%）
            {e.stages.find((s) => s.state === 'active') ? ` · 進行中：${e.stages.find((s) => s.state === 'active')?.label}` : ''}
          </div>
        </div>
      ),
    },
    {
      key: 'targets',
      header: '目標句',
      render: (e) =>
        e.targetLines.length > 0 ? (
          <div className="inline-tags">
            {e.targetLines.slice(0, 3).map((t) => (
              <Badge key={t} tone="neutral">
                {t}
              </Badge>
            ))}
          </div>
        ) : (
          <span className="muted">—</span>
        ),
    },
    {
      key: 'ops',
      header: '',
      align: 'right',
      render: (e) => (
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => {
            if (e.id === 'EP07') onNavigate('episode');
            else if (e.id === 'EP08') onNavigate('script');
            else pushNotice(`已選擇 ${e.code}（mock：僅 EP07 有完整示範資料）`);
          }}
        >
          {e.id === 'EP07' ? '開啟集數詳情 →' : e.id === 'EP08' ? '開啟劇本分鏡 →' : '查看'}
        </button>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={2}
        title="系列"
        priorities={['P0-MVP']}
        subtitle="系列清單、集數 10 階段進度條、audio_policy（native／native_music_off／external_dub）與匯入設定。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => pushNotice('從 Ollie 包匯入：curriculum.json／series specs／episode.json（mock，一鍵匯入）')}>
              匯入 Ollie 包
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('從 rea-video 逆向分析結果匯入（mock）')}>
              匯入 rea-video 結果
            </button>
            <button type="button" className="btn btn-primary" onClick={() => pushNotice('已建立新系列草稿（mock：POST /series）')}>
              ＋ 新建系列
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <Tabs
        items={SERIES_LIST.map((s) => ({ id: s.id, label: s.title, count: s.episodes.length }))}
        active={series.id}
        onChange={setSeriesId}
      />

      <div className="grid-2 grid-aside">
        <Panel
          title={series.title}
          subtitle={series.description}
          actions={<Badge tone={series.aspect === '16:9' ? 'info' : 'p1'}>{series.aspect} · {series.resolution}</Badge>}
        >
          <div className="kv-grid">
            <div className="kv">
              <span className="kv-key">畫幅／解析度</span>
              <span className="kv-val">{series.aspect} · {series.resolution}</span>
            </div>
            <div className="kv">
              <span className="kv-key">幀數／fps（秒數由此推算）</span>
              <span className="kv-val mono">
                {series.frames} 幀 @ {series.fps}fps = {(series.frames / series.fps).toFixed(2)}s／段 · 一集 {series.episodes[0]?.stages.length === 10 ? '9 段 ≈ 110.25s' : '—'}
              </span>
            </div>
            <div className="kv">
              <span className="kv-key">語言</span>
              <span className="kv-val">{series.language}</span>
            </div>
            <div className="kv">
              <span className="kv-key">風格 LoRA</span>
              <span className="kv-val">{series.styleSku}</span>
            </div>
            <div className="kv">
              <span className="kv-key">規則集</span>
              <span className="kv-val">{series.ruleSet}</span>
            </div>
            <div className="kv">
              <span className="kv-key">集數</span>
              <span className="kv-val">{series.episodes.length} 集（{series.episodes.filter((e) => e.stages.every((s) => s.state === 'done')).length} 集已交付）</span>
            </div>
          </div>

          <div className="list-divider" />
          <h3 className="section-title">audio_policy（系列層，PATCH /series/{'{id}'}/audio-policy）</h3>
          <div className="policy-grid">
            {(Object.keys(AUDIO_POLICY_META) as AudioPolicy[]).map((p) => {
              const meta = AUDIO_POLICY_META[p];
              const checked = currentPolicy === p;
              return (
                <button
                  type="button"
                  key={p}
                  className={`policy-card ${checked ? 'is-active' : ''}`}
                  onClick={() => {
                    setPolicyOverride((prev) => ({ ...prev, [series.id]: p }));
                    pushNotice(`audio_policy 預覽切換為 ${p}（未儲存；按「儲存音訊政策」才會 PUT）`);
                  }}
                  aria-pressed={checked}
                >
                  <div className="policy-head">
                    <span className="radio" aria-hidden="true">{checked ? '●' : '○'}</span>
                    <span className="mono policy-name">{meta.label}</span>
                    <Badge tone={p === 'native' ? 'ok' : p === 'external_dub' ? 'info' : 'warn'}>{meta.badge}</Badge>
                  </div>
                  <div className="policy-desc">{meta.description}</div>
                  <div className="policy-detail">{meta.detail}</div>
                </button>
              );
            })}
          </div>
          <ActionRow>
            <button
              type="button"
              className="btn btn-primary"
              disabled={currentPolicy === series.audioPolicy}
              onClick={() => pushNotice(`已儲存 ${series.title} 的 audio_policy = ${currentPolicy}（mock PUT /series/${series.id}/audio-policy）`)}
            >
              儲存音訊政策
            </button>
            <button type="button" className="btn" onClick={() => setPolicyOverride((prev) => ({ ...prev, [series.id]: series.audioPolicy }))}>
              還原為已儲存值（{series.audioPolicy}）
            </button>
            <button type="button" className="btn" onClick={() => pushNotice(`已排程批次排產 ${series.title}（mock：per-episode produce，until=delivered）`)}>
              批量排產
            </button>
          </ActionRow>
          {currentPolicy !== series.audioPolicy && (
            <InfoNote tone="warn">
              尚未儲存：目前選 {currentPolicy}，已儲存值為 {series.audioPolicy}。切換政策不會改寫既有集數的已凍結 tracks；已生成的 cut 需跑變更影響預覽。
            </InfoNote>
          )}
          {currentPolicy === 'native' && (
            <InfoNote tone="ok">
              native 為預設：保留 H3 原生對白＋配樂；提示詞的 non_diegetic_music 必須寫明「low volume under the dialogue」，不另疊 tracks[music] 主配樂，避免雙重配樂。
            </InfoNote>
          )}
          {currentPolicy === 'external_dub' && (
            <InfoNote tone="warn">
              external_dub：Q0 閘門會加驗角色聲音卡同意／授權（voice_profile），逐句時間窗對齊且永不溢 12.25 秒；同意撤銷時相關 dub／audio_asset 標 stale 並阻擋交付。
            </InfoNote>
          )}
        </Panel>

        <Panel title="10 階段圖例" subtitle="每集 10 個階段一格一色；每個階段可單獨重跑、從斷點續跑。">
          <div className="stage-legend">
            {EPISODE_STAGE_LABELS.map((label, i) => (
              <div className="stage-legend-item" key={label}>
                <span className="legend-index">{i + 1}</span>
                <span>{label}</span>
                {i === 0 && <Badge tone="neutral">立項</Badge>}
                {i === 2 && <Badge tone="p0mvp">Q0</Badge>}
                {i === 5 && <Badge tone="info">Q1 + Q1a</Badge>}
                {i === 6 && <Badge tone="shadow">Q2 · VLM 影子</Badge>}
                {i === 9 && <Badge tone="warn">Q3</Badge>}
              </div>
            ))}
          </div>
          <div className="list-divider" />
          <div className="legend-row">
            <span className="legend-swatch stage-done" /> 完成
            <span className="legend-swatch stage-active" /> 進行中
            <span className="legend-swatch stage-blocked" /> 受阻
            <span className="legend-swatch stage-todo" /> 未開始
          </div>
          <h3 className="section-title">狀態機</h3>
          <p className="text-small muted">
            planned → prompting → ready → rendering → rendered → in_review → approved | rejected → retake → … → cut_frozen → assembled → subtitled → final_review → delivered；另有 failed（重試 3 次後擱置）與 parked（人工擱置）；版本被替換時舊簽核標 stale。
          </p>
          <h3 className="section-title">磁碟與路徑</h3>
          <p className="text-small muted">
            根目錄 <span className="mono">D:\TelaStudio</span>（剩餘 1.86 TB）；歸檔 <span className="mono">E:\TelaStudioArchive</span>；備份 <span className="mono">D:\TelaStudioBackup</span>；不使用 C:。
          </p>
        </Panel>
      </div>

      <Panel title={`${series.title} · 集數清單`} subtitle="集數進度條（10 階段一格一色）；點擊開啟對應頁面。" padded={false}>
        <Table columns={episodeColumns} rows={series.episodes} rowKey={(e) => e.id} />
      </Panel>
    </div>
  );
}
