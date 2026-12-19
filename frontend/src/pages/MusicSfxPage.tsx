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
  Waveform,
  type Column,
} from '../components/ui';
import { MUSIC_CANDIDATES, MUSIC_LIBRARY } from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { MusicCandidate, MusicLibraryItem } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveMusicSfxPage } from './live/LiveMusicSfxPage';

type TabId = 'music' | 'sfx' | 'library';

const KINDS: MusicCandidate['kind'][] = ['配樂', '片頭尾 jingle', '環境音', '音效'];

export function MusicSfxPage(props: PageProps) {
  return api.mode === 'live' ? <LiveMusicSfxPage {...props} /> : <MockMusicSfxPage {...props} />;
}

function MockMusicSfxPage({ onNavigate }: PageProps) {
  const [tab, setTab] = useState<TabId>('music');
  const [kind, setKind] = useState<MusicCandidate['kind']>('配樂');
  const [style, setStyle] = useState('light acoustic ukulele, glockenspiel, storybook, warm');
  const [lyrics, setLyrics] = useState('');
  const [bpm, setBpm] = useState(92);
  const [duration, setDuration] = useState(24);
  const [instrumental, setInstrumental] = useState(true);
  const [provider, setProvider] = useState<'ace-step' | 'suno' | 'elevenlabs' | 'lyria'>('ace-step');
  const [candidates, setCandidates] = useState<MusicCandidate[]>(MUSIC_CANDIDATES.map((c) => ({ ...c })));
  const [library, setLibrary] = useState<MusicLibraryItem[]>(MUSIC_LIBRARY);
  const [playingId, setPlayingId] = useState<string | null>(null);
  const [generating, setGenerating] = useState(false);
  const [notice, pushNotice] = useNotice();

  const selectTab = (id: TabId) => {
    setTab(id);
    if (id === 'sfx') setKind('音效');
    if (id === 'music') setKind((k) => (k === '音效' ? '配樂' : k));
  };

  const generate = () => {
    if (provider !== 'ace-step') {
      pushNotice('線上音樂供應商（Suno V6／ElevenLabs Music v2／Lyria 3）列 P1／有金鑰與預算時才啟用；請改用本地 ACE-Step 1.5（mock）');
      return;
    }
    setGenerating(true);
    window.setTimeout(() => {
      const newCandidate: MusicCandidate = {
        id: `mus_gen_${Date.now().toString(36)}`,
        title: kind === '音效' ? `SFX · ${style.split(',')[0]}` : `${kind} · ${style.split(',')[0]}`,
        kind,
        style,
        bpm,
        durationSec: duration,
        instrumental,
        provider: '本地 ACE-Step 1.5',
        model: 'ace-step-1.5',
        seed: Math.floor(Math.random() * 9000) + 1000,
        licenseStatus: 'local_mit',
        state: 'candidate',
        loop: kind === '配樂' || kind === '環境音',
      };
      setCandidates((list) => [newCandidate, ...list]);
      setGenerating(false);
      pushNotice(`ACE-Step 1.5 生成完成：${newCandidate.title}（${duration}s · ${bpm} BPM · ${instrumental ? 'instrumental' : 'vocals'} · seed ${newCandidate.seed}；mock）`);
    }, 650);
  };

  const pick = (c: MusicCandidate) => {
    setCandidates((list) => list.map((x) => ({ ...x, state: x.id === c.id ? 'selected' : x.state === 'selected' ? 'candidate' : x.state })));
    setLibrary((list) => {
      if (list.some((l) => l.title === c.title)) return list;
      const item: MusicLibraryItem = {
        id: `lib_${c.id}`,
        title: c.title,
        kind: c.kind,
        style: c.style,
        bpm: c.bpm,
        durationSec: c.durationSec,
        source: c.provider,
        version: 1,
        licenseStatus: c.licenseStatus,
        usedIn: 'EP07 tracks[music]',
        loudness: '-19.4 LUFS（ducking）',
        tags: ['ace-step', 'new'],
      };
      return [item, ...list];
    });
    pushNotice(`已選用「${c.title}」並套入 EP07 tracks[music]（POST /episodes/EP07/music:select；-16 LUFS、ducking、true peak 檢查；mock）`);
  };

  const libraryColumns: Column<MusicLibraryItem>[] = [
    {
      key: 'title',
      header: '曲目',
      render: (m) => (
        <div>
          <div className="cell-strong">{m.title}</div>
          <div className="cell-sub">{m.style}</div>
        </div>
      ),
    },
    { key: 'kind', header: '類型', render: (m) => <Badge tone="neutral">{m.kind}</Badge> },
    {
      key: 'meta',
      header: 'BPM／長度',
      render: (m) => (
        <span className="mono">
          {m.bpm > 0 ? `${m.bpm} BPM` : '自由節奏'} · {m.durationSec}s
        </span>
      ),
    },
    {
      key: 'source',
      header: '來源 / 模型 / 版本',
      render: (m) => (
        <div>
          <div className="small">{m.source}</div>
          <div className="cell-sub mono">v{m.version} · {m.loudness}</div>
        </div>
      ),
    },
    { key: 'license', header: 'license_status', render: (m) => <StateBadge state={m.licenseStatus} /> },
    { key: 'used', header: '使用中', render: (m) => <span>{m.usedIn}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (m) => (
        <div className="inline-btns">
          <button type="button" className="btn btn-sm" onClick={() => setPlayingId(playingId === m.id ? null : m.id)}>
            {playingId === m.id ? '❚❚ 停止' : '▶ 試聽'}
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => pushNotice(m.licenseStatus === 'unverified' ? `「${m.title}」license_status=unverified：未確認授權不可進入 delivered（mock 已阻擋）` : `已將「${m.title}」加入 EP07 候選（mock）`)}
          >
            {m.licenseStatus === 'unverified' ? '確認授權' : '套入時間線'}
          </button>
        </div>
      ),
    },
  ];

  const selectedCandidate = candidates.find((c) => c.state === 'selected');

  return (
    <div className="page">
      <PageHeader
        index={9}
        title="音樂與音效"
        priorities={['P0-上線']}
        subtitle="Music & SFX Studio：文字／風格／歌詞／BPM／時長 → 配樂、片頭尾 jingle、環境音、音效；本地 ACE-Step 1.5（MIT、<4 GB VRAM）優先，線上供應商列 P1。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => pushNotice('已上傳音檔至音樂庫（mock；需記錄來源與 license_status）')}>
              ⬆ 上傳音檔
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('timeline')}>
              前往剪輯時間線 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />
      <InfoNote tone="info">
        mock 模式：此頁保留 mock.ts 展示（不發網路請求）；切換 VITE_API_MODE=live 後改走 /audio/music:generate、/audio/sfx:generate、/audio/generations/{'{id}'}、/audio/tracks、/library/music、/episodes/{'{ep}'}/music:select、/audio/delivery-gate（fake adapters，見 LiveMusicSfxPage）。
      </InfoNote>

      <div className="stat-grid stat-grid-4">
        <StatTile label="候選" value={`${candidates.length} 首`} hint={`已選用 1 首：${selectedCandidate?.title ?? '—'}`} tone="info" icon="♪" />
        <StatTile label="音樂庫" value={`${library.length} 首`} hint="每筆記錄來源、模型、版本與授權狀態" tone="ok" icon="▤" />
        <StatTile label="本地模型" value="ACE-Step 1.5" hint="MIT · <4 GB VRAM · 支援人聲／歌詞／LoRA" tone="p0launch" icon="◈" />
        <StatTile label="音訊目標" value="-16 LUFS" hint="true peak ≤ -1.0 dBTP · 側鏈 ducking · 保留 stems" tone="ok" icon="◉" />
      </div>

      <Tabs
        items={[
          { id: 'music', label: '音樂生成', count: candidates.length },
          { id: 'sfx', label: '音效／環境音' },
          { id: 'library', label: '音樂庫', count: library.length },
        ]}
        active={tab}
        onChange={(id) => selectTab(id as TabId)}
      />

      {tab !== 'library' && (
        <div className="grid-2 grid-aside">
          <Panel
            title={tab === 'sfx' ? '音效／環境音生成表單（POST /audio/sfx:generate）' : '配樂生成表單（POST /audio/music:generate）'}
            subtitle="本地 ACE-Step 1.5 優先；線上 Suno V6／ElevenLabs Music v2／Lyria 3 列 P1（有金鑰與預算才開）。"
          >
            <div className="form-grid">
              <label className="field">
                <span className="field-label">類型</span>
                <select className="input" value={kind} onChange={(e) => setKind(e.target.value as MusicCandidate['kind'])}>
                  {KINDS.map((k) => (
                    <option key={k} value={k}>
                      {k}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span className="field-label">模型 / 供應商</span>
                <select className="input" value={provider} onChange={(e) => setProvider(e.target.value as typeof provider)}>
                  <option value="ace-step">本地 ACE-Step 1.5（MIT，&lt;4 GB VRAM）</option>
                  <option value="suno">Suno V6（線上，P1，約 $0.075–0.15/次）</option>
                  <option value="elevenlabs">ElevenLabs Music v2（線上，P1，約 $0.69/分鐘）</option>
                  <option value="lyria">Lyria 3 / Pro（線上，P1，約 30 秒）</option>
                </select>
              </label>
              <label className="field field-wide">
                <span className="field-label">風格（文字描述）</span>
                <input className="input" value={style} onChange={(e) => setStyle(e.target.value)} placeholder="例：playful ukulele, glockenspiel, happy" />
              </label>
              <label className="field field-wide">
                <span className="field-label">歌詞（instrumental 時可留空；ACE-Step 支援人聲／歌詞）</span>
                <textarea className="editor-area" rows={3} value={lyrics} onChange={(e) => setLyrics(e.target.value)} placeholder="例：[Verse] Colors all around, yellow, blue and red..." />
              </label>
              <label className="field">
                <span className="field-label">BPM（{bpm}）</span>
                <input className="range" type="range" min={60} max={160} value={bpm} onChange={(e) => setBpm(Number(e.target.value))} />
              </label>
              <label className="field">
                <span className="field-label">時長（{duration}s）</span>
                <input className="range" type="range" min={5} max={60} value={duration} onChange={(e) => setDuration(Number(e.target.value))} />
              </label>
              <label className="field field-check">
                <input type="checkbox" checked={instrumental} onChange={(e) => setInstrumental(e.target.checked)} />
                <span>instrumental（純音樂，無人聲）</span>
              </label>
            </div>
            <ActionRow>
              <button type="button" className="btn btn-primary" onClick={generate} disabled={generating || style.trim().length === 0}>
                {generating ? 'ACE-Step 生成中…' : '♪ 生成候選（2–4 首）'}
              </button>
              <button type="button" className="btn" onClick={() => { setStyle('playful ukulele, glockenspiel, happy'); setBpm(96); setDuration(8); setKind('片頭尾 jingle'); }}>
                套用片頭 jingle 範本
              </button>
              <button type="button" className="btn" onClick={() => pushNotice('已送出外送白名單檢查：本地 ACE-Step 不外送；線上供應商需 per-series 白名單與預算（mock）')}>
                檢查外送白名單
              </button>
            </ActionRow>
            {generating && <Progress value={72} tone="info" label="推論中（mock 估時 3–10 秒／首）" />}
            <InfoNote tone="info">
              音訊 QA：無突兀切換／爆音、與對白平衡；每條音軌先各自 loudnorm，總混 -16 LUFS 並驗證 true peak；保留 stems 與 sidecar JSON（模型、seed、參數、授權、版本）。
            </InfoNote>
          </Panel>

          <Panel title="生成提示與授權規則" subtitle="音樂／音效的來源與授權可追溯。">
            <ul className="plain-list">
              <li><Badge tone="p0launch">P0-上線</Badge> 本地 ACE-Step 1.5（MIT）為首選；開源、授權清楚、VRAM &lt;4 GB。</li>
              <li><Badge tone="p1">P1</Badge> 線上 Suno V6／ElevenLabs Music v2／Lyria 3：需金鑰、外送白名單與預算；外送前 UI 顯示提示。</li>
              <li><Badge tone="warn">授權</Badge> 線上來源 <span className="mono">license_status</span> 預設 <span className="mono">unverified</span>；未確認不可進入 <span className="mono">delivered</span>。</li>
              <li><Badge tone="neutral">版本</Badge> 每次生成都是新版本，舊版不覆蓋；sidecar 記錄模型、seed、參數、授權。</li>
              <li><Badge tone="p0mvp">整合</Badge> 選用後套入 <span className="mono">episode_cut.tracks[music]</span>（帶 asset_id＋version），觸發變更影響預覽與 -16 LUFS／ducking。</li>
            </ul>
            <div className="list-divider" />
            <h3 className="section-title">候選試聽（點「選用」套入 EP07）</h3>
            <div className="candidate-grid">
              {candidates.length === 0 ? (
                <EmptyState icon="♪" title="尚未生成候選" />
              ) : (
                candidates.map((c) => (
                  <div className={`candidate-card ${c.state === 'selected' ? 'is-selected' : ''}`} key={c.id}>
                    <div className="candidate-head">
                      <div>
                        <div className="cell-strong">{c.title}</div>
                        <div className="cell-sub">{c.style}</div>
                      </div>
                      <StateBadge state={c.licenseStatus} />
                    </div>
                    <Waveform seed={c.seed} active={playingId === c.id} />
                    <div className="candidate-meta mono">
                      {c.kind} · {c.bpm > 0 ? `${c.bpm} BPM` : '自由節奏'} · {c.durationSec}s · {c.instrumental ? 'instrumental' : 'vocals'} · seed {c.seed}
                    </div>
                    <div className="candidate-meta cell-sub">
                      {c.provider} · {c.model} · {c.loop ? 'loop' : 'fade out'}
                    </div>
                    <div className="candidate-actions">
                      <button type="button" className="btn btn-sm" onClick={() => setPlayingId(playingId === c.id ? null : c.id)}>
                        {playingId === c.id ? '❚❚ 停止' : '▶ 試聽'}
                      </button>
                      <button type="button" className={`btn btn-sm ${c.state === 'selected' ? 'btn-primary' : ''}`} onClick={() => pick(c)}>
                        {c.state === 'selected' ? '✓ 已選用' : '選用'}
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          setCandidates((list) => list.map((x) => (x.id === c.id ? { ...x, loop: !x.loop } : x)));
                          pushNotice(`「${c.title}」loop/fade 切換為 ${!c.loop ? 'loop' : 'fade out'}（mock）`);
                        }}
                      >
                        {c.loop ? 'loop：開' : 'loop：關'}
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => {
                          setCandidates((list) => list.filter((x) => x.id !== c.id));
                          if (playingId === c.id) setPlayingId(null);
                          pushNotice(`已丟棄候選「${c.title}」（mock）`);
                        }}
                      >
                        丟棄
                      </button>
                    </div>
                  </div>
                ))
              )}
            </div>
          </Panel>
        </div>
      )}

      {tab === 'library' && (
        <Panel
          title="音樂庫（GET /library/music）"
          subtitle="標籤、license_status、來源／模型資訊、版本；未確認授權不可進入 delivered。"
          padded={false}
          actions={<Badge tone="p0launch">本地 ACE-Step MIT 優先</Badge>}
        >
          <Table columns={libraryColumns} rows={library} rowKey={(m) => m.id} dense />
          <div className="panel-foot-note">
            目前 library：{library.length} 首；其中 local_mit {library.filter((m) => m.licenseStatus === 'local_mit').length} 首、verified {library.filter((m) => m.licenseStatus === 'verified').length} 首、unverified {library.filter((m) => m.licenseStatus === 'unverified').length} 首（unverified 會阻擋交付）。
          </div>
        </Panel>
      )}
    </div>
  );
}
