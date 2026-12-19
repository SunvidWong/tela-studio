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
  Waveform,
  type Column,
} from '../components/ui';
import { DUBBING_LINES, VOICE_PROFILES } from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { DubbingLine, VoiceProfile } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveVoicePage } from './live/LiveVoicePage';

const VOICE_STATE_LABEL: Record<VoiceProfile['state'], string> = {
  active: '同意有效',
  expiring: '即將到期',
  missing: '缺同意書',
  revoked: '已撤銷',
};

export function VoicePage(props: PageProps) {
  return api.mode === 'live' ? <LiveVoicePage {...props} /> : <MockVoicePage {...props} />;
}

function MockVoicePage({ onNavigate }: PageProps) {
  const [voices, setVoices] = useState<VoiceProfile[]>(VOICE_PROFILES.map((v) => ({ ...v })));
  const [lines, setLines] = useState<DubbingLine[]>(DUBBING_LINES.map((l) => ({ ...l })));
  const [playingVoice, setPlayingVoice] = useState<string | null>(null);
  const [notice, pushNotice] = useNotice();

  const activeCount = voices.filter((v) => v.state === 'active').length;
  const blockedCount = voices.filter((v) => v.state === 'missing' || v.state === 'revoked').length;
  const overflowCount = lines.filter((l) => l.state === 'overflow' || l.state === 'warning').length;

  const revoke = (v: VoiceProfile) => {
    setVoices((list) => list.map((x) => (x.id === v.id ? { ...x, state: 'revoked', expiresInDays: 0, expiresAt: '（已撤銷）' } : x)));
    setLines((list) => list.map((l) => (l.speaker.toLowerCase().includes(v.id.replace('voice_', '')) ? { ...l, state: 'stale' } : l)));
    pushNotice(`已撤銷 ${v.character} 的聲音同意（POST /voices/${v.id}/revoke，voice scope）：相關 dub／audio_asset 標 stale、阻擋交付，寫入 audit（mock）`);
  };

  const voiceColumns: Column<DubbingLine>[] = [
    {
      key: 'shot',
      header: '段落／說話者',
      render: (l) => (
        <div>
          <div className="mono cell-strong">{l.shotId}</div>
          <div className="cell-sub">{l.speaker}</div>
        </div>
      ),
    },
    {
      key: 'text',
      header: '台詞（英文原文／繁中釋義）',
      render: (l) => (
        <div>
          <div className="dialogue-en">“{l.textEn}”</div>
          <div className="cell-sub">{l.glossZh}（不送配音）</div>
        </div>
      ),
    },
    { key: 'window', header: '時間窗（分鏡拍起訖幀）', align: 'right', render: (l) => <span className="mono">{l.windowSec.toFixed(2)}s</span> },
    { key: 'tts', header: 'TTS 時長', align: 'right', render: (l) => <span className="mono">{l.ttsDurSec.toFixed(2)}s</span> },
    {
      key: 'stretch',
      header: '±8% time-stretch',
      align: 'right',
      render: (l) =>
        l.stretchPct < 0 ? (
          <Badge tone={l.stretchPct >= -8 ? 'info' : 'danger'}>{l.stretchPct.toFixed(1)}%</Badge>
        ) : (
          <span className="muted">0%</span>
        ),
    },
    {
      key: 'strategy',
      header: '策略',
      render: (l) => (
        <Badge tone={l.strategy === '原生音訊' ? 'ok' : l.strategy === '±8% time-stretch' ? 'info' : l.strategy === 'LLM 縮句' ? 'warn' : 'danger'}>{l.strategy}</Badge>
      ),
    },
    { key: 'state', header: '狀態', render: (l) => <StateBadge state={l.state} /> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (l) => (
        <div className="inline-btns">
          {(l.state === 'warning' || l.state === 'overflow') && (
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() => {
                setLines((list) =>
                  list.map((x) =>
                    x.id === l.id
                      ? { ...x, state: 'ok', strategy: 'LLM 縮句', ttsDurSec: +(x.windowSec - 0.15).toFixed(2), stretchPct: 0 }
                      : x,
                  ),
                );
                pushNotice(`已對 ${l.shotId} 套用 LLM 縮句重寫：新 TTS 時長 ${(l.windowSec - 0.15).toFixed(2)}s ≤ 時間窗 ${l.windowSec.toFixed(2)}s（永不溢 12.25s；mock）`);
              }}
            >
              縮句重寫
            </button>
          )}
          {l.state === 'stale' ? (
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                setLines((list) => list.map((x) => (x.id === l.id ? { ...x, state: 'ok' } : x)));
                pushNotice(`已重跑 ${l.shotId} 逐句 TTS（mock；舊版保留在版本歷史）`);
              }}
            >
              重跑（stale）
            </button>
          ) : (
            <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已合成 ${l.shotId} 逐句 TTS：${l.speaker}（mock POST /dubbing/jobs）`)}>
              重跑
            </button>
          )}
        </div>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={10}
        title="配音與聲音"
        priorities={['P0-上線']}
        subtitle="Dubbing & Voice Studio：角色聲音卡（同意／到期／撤銷）、對白策略（原生優先）、TTS 逐句時間窗、±8% time-stretch、混音與 stems。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => pushNotice('已建立新聲音卡草稿（POST /voices；需 voice scope 與同意簽署檔 hash）')}>
              ＋ 新建聲音卡
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已呼叫 voices:design：Qwen3-TTS Voice Design 產生候選音色（mock）')}>
              聲音設計（voices:design）
            </button>
            <button type="button" className="btn btn-primary" onClick={() => pushNotice('已建立配音工單：POST /dubbing/jobs（EP07 · Qwen3-TTS 本地 · 逐句對齊字幕時間戳；mock）')}>
              建立配音工單
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />
      <InfoNote tone="info">
        mock 模式：此頁保留 mock.ts 展示（不發網路請求）；切換 VITE_API_MODE=live 後改走 /voices、/voices:design、/voices/{'{id}'}/clone|revoke、/approvals、/audio/dialogue-strategy、/dubbing/jobs、/episodes/{'{ep}'}/dub、/audio/delivery-gate（/audio/lipsync 為 501 planned，見 LiveVoicePage）。
      </InfoNote>

      <div className="stat-grid stat-grid-4">
        <StatTile label="角色聲音卡" value={`${voices.length} 張`} hint={`有效 ${activeCount} · 缺同意／已撤銷 ${blockedCount}`} tone={blockedCount > 0 ? 'warn' : 'ok'} icon="◍" />
        <StatTile label="對白策略" value="H3 原生優先" hint="原生音訊＋Whisper 核對；失敗且重生 2 次仍錯才走 TTS／external_dub" tone="ok" icon="◎" />
        <StatTile label="超窗待處理" value={`${overflowCount} 句`} hint="±8% time-stretch → LLM 縮句 → 人工；永不溢 12.25s" tone={overflowCount > 0 ? 'warn' : 'ok'} icon="⚠" />
        <StatTile label="混音目標" value="-16 LUFS" hint="stems 保留 · true peak ≤ -1.0 dBTP · ducking 側鏈" tone="info" icon="♪" />
      </div>

      <Panel
        title="角色聲音卡（GET /voices）"
        subtitle="參考音檔、語言、描述、語速／情緒、同意／授權簽署 hash、用途範圍、到期日與狀態；同意撤銷會級聯。"
      >
        <div className="voice-grid">
          {voices.map((v) => (
            <div className={`voice-card voice-${v.state}`} key={v.id}>
              <div className="voice-head">
                <div>
                  <div className="cell-strong">{v.character}</div>
                  <div className="cell-sub">
                    {v.provider} · {v.language} · {v.style}
                  </div>
                </div>
                <StateBadge state={v.state} label={VOICE_STATE_LABEL[v.state]} />
              </div>
              <div className="voice-desc">{v.description}</div>
              <Waveform seed={v.id.length * 7} active={playingVoice === v.id} />
              <div className="kv-grid kv-single voice-kv">
                <div className="kv">
                  <span className="kv-key">參考音檔</span>
                  <span className="kv-val mono">{v.refAudio}</span>
                </div>
                <div className="kv">
                  <span className="kv-key">同意簽署 hash</span>
                  <span className={`kv-val mono ${v.consentHash.startsWith('—') ? 'text-danger' : ''}`}>{v.consentHash}</span>
                </div>
                <div className="kv">
                  <span className="kv-key">用途範圍</span>
                  <span className="kv-val">{v.purpose}</span>
                </div>
                <div className="kv">
                  <span className="kv-key">到期日</span>
                  <span className={`kv-val mono ${v.expiresInDays <= 14 && v.expiresInDays > 0 ? 'text-warn' : v.state === 'revoked' ? 'text-danger' : ''}`}>
                    {v.expiresAt}
                    {v.expiresInDays > 0 ? `（剩 ${v.expiresInDays} 天）` : ''}
                  </span>
                </div>
              </div>
              {v.state === 'expiring' && (
                <InfoNote tone="warn">同意將於 {v.expiresInDays} 天後到期：請提前續簽，到期後 external_dub／TTS 會被 Q0 阻擋。</InfoNote>
              )}
              {v.state === 'missing' && (
                <InfoNote tone="danger">缺同意書：不可克隆、不可用於 external_dub；Q0 會擋渲染（external_dub 時檢查聲音卡同意）。</InfoNote>
              )}
              {v.state === 'revoked' && (
                <InfoNote tone="danger">已撤銷同意（POST /voices/{'{id}'}/revoke）：相關 dub／audio_asset 已標 stale 並阻擋交付；稽核紀錄已寫入。</InfoNote>
              )}
              <div className="voice-actions">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={v.state === 'missing' || v.state === 'revoked'}
                  onClick={() => setPlayingVoice(playingVoice === v.id ? null : v.id)}
                >
                  {playingVoice === v.id ? '❚❚ 停止試聽' : '▶ 試聽'}
                </button>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已開啟 ${v.character} 聲音卡編輯（mock；變更需 voice scope）`)}>
                  編輯
                </button>
                {v.state === 'missing' && (
                  <button type="button" className="btn btn-sm btn-primary" onClick={() => pushNotice(`已上傳 ${v.character} 同意簽署檔：hash 0x…已記錄（mock POST /voices/${v.id}/consent）`)}>
                    補簽同意
                  </button>
                )}
                {(v.state === 'active' || v.state === 'expiring') && (
                  <button type="button" className="btn btn-sm btn-danger" onClick={() => revoke(v)}>
                    撤銷同意（級聯）
                  </button>
                )}
                {v.state === 'revoked' && (
                  <button type="button" className="btn btn-sm" onClick={() => pushNotice(`撤銷影響清單：${v.character} 相關 dub 2 句、audio_asset 1 筆已 stale；重新簽署前不可交付（mock）`)}>
                    查看級聯影響
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
        <InfoNote tone="info">
          聲音克隆（POST /voices/{'{id}'}/clone）需 <span className="mono">voice</span> scope ＋ 同意紀錄 ＋ 人工審批（approval_request）；禁止未授權模仿真實人物。線上 TTS／Dubbing（MiniMax Speech 2.8 HD、Qwen-Audio-3.0-TTS、ElevenLabs Dubbing v2）列 P1。
        </InfoNote>
      </Panel>

      <div className="grid-2 grid-aside">
        <Panel
          title="配音工單 · EP07（逐句時間窗）"
          subtitle="每句由分鏡拍起訖幀得時間窗；TTS 超窗先 ±8% time-stretch，再超則 LLM 縮句重寫，最後人工；永不溢 12.25 秒。"
          padded={false}
          actions={
            <div className="inline-tags">
              <Badge tone="info">Qwen3-TTS（本地 ~4 GB）</Badge>
              <Badge tone="neutral">job dubbing_ep07_v2</Badge>
            </div>
          }
        >
          <Table columns={voiceColumns} rows={lines} rowKey={(l) => l.id} dense />
          <div className="panel-foot-note">
            目前工單：{lines.filter((l) => l.state === 'ok').length} 句 ok、{lines.filter((l) => l.state === 'warning').length} 句待縮句、{lines.filter((l) => l.state === 'overflow').length} 句超窗需人工、{lines.filter((l) => l.state === 'stale').length} 句 stale；全長 110.25s（9 段 × 12.25s）。
          </div>
        </Panel>

        <div className="stack">
          <Panel title="對白策略（預設：原生音訊優先）" subtitle="Ollie 英語教學片台詞發音正確性優先；不輕易走 TTS。">
            <ol className="strategy-steps">
              <li className="strategy-step is-on">
                <span className="step-num">1</span>
                <div>
                  <div className="cell-strong">沿用 H3 原生音訊＋Whisper 核對</div>
                  <div className="cell-sub">native／native_music_off 系列預設；Whisper 只標疑點，不自動判退。</div>
                </div>
              </li>
              <li className="strategy-step is-on">
                <span className="step-num">2</span>
                <div>
                  <div className="cell-strong">核對失敗 → 換種子重生（最多 2 次）</div>
                  <div className="cell-sub">第 2 次仍錯才進入下一步；不做自動放行。</div>
                </div>
              </li>
              <li className="strategy-step">
                <span className="step-num">3</span>
                <div>
                  <div className="cell-strong">TTS 後期替換／external_dub</div>
                  <div className="cell-sub">Qwen3-TTS 本地（~4 GB）／VoxCPM2（~8 GB、30 語言＋9 方言）；線上次選列 P1。</div>
                </div>
              </li>
              <li className="strategy-step">
                <span className="step-num">4</span>
                <div>
                  <div className="cell-strong">時長適配：±8% time-stretch → LLM 縮句 → 人工</div>
                  <div className="cell-sub">永不溢出 12.25s；逐句時間窗對齊字幕／分鏡時間戳。</div>
                </div>
              </li>
            </ol>
            <InfoNote tone="warn">
              H3 <span className="mono">--audio forced/generate/none/&lt;path&gt;</span> 外部音訊驅動列 M0 實測；若 <span className="mono">--audio &lt;path&gt;</span> 不能驅動口型，需要 TBDub 口型同步（P1，~15–20 GB，可 CPU offload）。
            </InfoNote>
          </Panel>

          <Panel title="混音／stems 與回聽 QA" subtitle="逐句對齊 → 混音 → loudnorm → stems → 回聽。">
            <div className="stems-list">
              <div className="stem-row">
                <Badge tone="info">dialogue</Badge>
                <span className="mono small">EP07_dialogue_v2</span>
                <Progress value={86} tone="ok" />
                <span className="mono small">-16.2 LUFS</span>
              </div>
              <div className="stem-row">
                <Badge tone="p0launch">music</Badge>
                <span className="mono small">colors_jingle_v2（ducking）</span>
                <Progress value={64} tone="info" />
                <span className="mono small">-19.4 LUFS</span>
              </div>
              <div className="stem-row">
                <Badge tone="p1">sfx</Badge>
                <span className="mono small">garden_ambience_v1</span>
                <Progress value={38} tone="warn" />
                <span className="mono small">-24.0 LUFS</span>
              </div>
            </div>
            <div className="list-divider" />
            <h3 className="section-title">回聽 QA 清單</h3>
            <ul className="plain-list">
              <li>漏句檢查：Whisper 逐句比對，EP07 命中 19／20 句；1 句標疑點（EP07-04 第 2 句）。</li>
              <li>發音／聽感：只標疑點、抽樣人聽，不自動判退。</li>
              <li>時長：全部句 ≤ 時間窗、整段 ≤ 12.25s。</li>
              <li>音畫同步：對白起始 ±1 幀內；口型同步（TBDub）列 P1。</li>
            </ul>
            <ActionRow>
              <button type="button" className="btn btn-sm" onClick={() => pushNotice('已合併 mixes／stems 並跑 loudnorm（-16 LUFS、true peak ≤ -1.0 dBTP；mock）')}>
                混音並輸出 stems
              </button>
              <button type="button" className="btn btn-sm" onClick={() => pushNotice('已匯出配音資產：WAV stems＋逐句時間表＋sidecar JSON（mock）')}>
                匯出配音
              </button>
              <button type="button" className="btn btn-sm" onClick={() => onNavigate('timeline')}>
                前往剪輯時間線 →
              </button>
            </ActionRow>
          </Panel>
        </div>
      </div>
    </div>
  );
}
