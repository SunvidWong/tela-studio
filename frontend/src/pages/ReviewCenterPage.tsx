import { useCallback, useEffect, useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  KeyCap,
  PageHeader,
  Panel,
  Progress,
  StateBadge,
  StatTile,
  Thumb,
} from '../components/ui';
import { REVIEW_QUEUE } from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { BadgeTone, ReviewChecklistItem, ReviewItem } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveReviewCenterPage } from './live/LiveReviewCenterPage';

const GATE_TONE: Record<ReviewItem['gate'], BadgeTone> = {
  Q0: 'p0mvp',
  Q1: 'info',
  Q1a: 'info',
  Q2: 'shadow',
  Q3: 'warn',
};

const VERDICT_LABEL: Record<ReviewItem['state'], string> = {
  pending: '待判定',
  approved: '已通過',
  rejected: '已退回',
  unsure: '不確定',
  stale: '已失效 stale',
};

const CHECK_STATES: ReviewChecklistItem['state'][] = ['pass', 'fail', 'unsure', 'pass-flagged', 'todo'];

function checkTone(state: ReviewChecklistItem['state']): BadgeTone {
  switch (state) {
    case 'pass':
      return 'ok';
    case 'fail':
      return 'danger';
    case 'unsure':
      return 'warn';
    case 'pass-flagged':
      return 'info';
    default:
      return 'neutral';
  }
}

function checkLabel(state: ReviewChecklistItem['state']): string {
  switch (state) {
    case 'pass':
      return 'pass 通過';
    case 'fail':
      return 'fail 退回';
    case 'unsure':
      return 'unsure 不確定';
    case 'pass-flagged':
      return 'pass-flagged 保留標記';
    default:
      return '未檢查';
  }
}

export function ReviewCenterPage(props: PageProps) {
  return api.mode === 'live' ? <LiveReviewCenterPage {...props} /> : <MockReviewCenterPage {...props} />;
}

function MockReviewCenterPage({ onNavigate }: PageProps) {
  const [queue, setQueue] = useState<ReviewItem[]>(() => REVIEW_QUEUE.map((r) => ({ ...r, checklist: r.checklist.map((c) => ({ ...c })) })));
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [checkOverride, setCheckOverride] = useState<Record<string, ReviewChecklistItem['state']>>({});
  const [reasonByItem, setReasonByItem] = useState<Record<string, number | null>>({});
  const [playing, setPlaying] = useState(false);
  const [slow, setSlow] = useState(false);
  const [playSec, setPlaySec] = useState(0);
  const [actionLog, setActionLog] = useState<string[]>([]);
  const [notice, pushNotice] = useNotice();

  const selected = queue[selectedIndex];
  const reasonIdx = reasonByItem[selected.id] ?? null;

  const pushLog = useCallback((msg: string) => {
    const t = new Date().toLocaleTimeString('zh-TW', { hour12: false });
    setActionLog((prev) => [`${t} · ${msg}`, ...prev].slice(0, 12));
  }, []);

  const selectIndex = useCallback(
    (next: number) => {
      const safe = (next + queue.length) % queue.length;
      setSelectedIndex(safe);
      setPlaying(false);
      setPlaySec(0);
      return safe;
    },
    [queue.length],
  );

  const move = useCallback(
    (delta: number, keyLabel: string) => {
      const next = (selectedIndex + delta + queue.length) % queue.length;
      selectIndex(next);
      const item = queue[next];
      pushLog(`${keyLabel} → ${delta > 0 ? '下一項' : '上一項'}：${item.id}「${item.title}」`);
    },
    [queue, selectedIndex, selectIndex, pushLog],
  );

  const applyVerdict = useCallback(
    (verdict: 'approved' | 'rejected' | 'unsure', keyLabel: string) => {
      const item = queue[selectedIndex];
      if (item.state === 'stale') {
        pushLog(`${keyLabel} → 拒絕送出：${item.id} 已 stale（expected_version 不符會回 409），請先重跑版本`);
        pushNotice(`409：${item.id} 已失效（stale），不沿用舊通過結果`);
        return;
      }
      setQueue((list) => list.map((r, i) => (i === selectedIndex ? { ...r, state: verdict } : r)));
      const label = VERDICT_LABEL[verdict];
      const reason = reasonByItem[item.id] !== null && reasonByItem[item.id] !== undefined ? item.reasonTags[reasonByItem[item.id] as number] : null;
      pushLog(`${keyLabel} → ${label}：${item.subjectId} v${item.version}${reason ? `（原因：${reason}）` : ''} · POST /reviews/${item.id}/verdict`);
      pushNotice(`已送出判定：${item.id} → ${label}（帶 subject_type=${item.subjectType}、subject_id=${item.subjectId}、expected_version=${item.version}；mock）`);
    },
    [queue, selectedIndex, reasonByItem, pushLog, pushNotice],
  );

  const pickReason = useCallback(
    (idx: number) => {
      const item = queue[selectedIndex];
      if (idx < 0 || idx >= item.reasonTags.length) {
        pushLog(`數字鍵 ${idx + 1} → 此主體沒有第 ${idx + 1} 個原因標籤`);
        return;
      }
      setReasonByItem((prev) => ({ ...prev, [item.id]: idx }));
      pushLog(`數字鍵 ${idx + 1} → 原因標籤「${item.reasonTags[idx]}」`);
    },
    [queue, selectedIndex, pushLog],
  );

  const togglePlay = useCallback(() => {
    setPlaying((p) => {
      pushLog(`Space → ${p ? '暫停' : '播放'}（${slow ? '0.5x 慢放' : '1.0x'}）`);
      return !p;
    });
  }, [slow, pushLog]);

  const toggleSlow = useCallback(() => {
    setSlow((s) => {
      pushLog(`S → 慢放 ${s ? '關閉（1.0x）' : '開啟（0.5x）'}`);
      return !s;
    });
  }, [pushLog]);

  /* 鍵盤快捷鍵：J/K 切換、P 通過、F 退回、U 不確定、1–9 原因標籤、Space 播放／暫停、S 慢放 */
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable)) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const key = e.key.toLowerCase();
      if (key === 'j') {
        e.preventDefault();
        move(1, 'J');
      } else if (key === 'k') {
        e.preventDefault();
        move(-1, 'K');
      } else if (key === 'p') {
        e.preventDefault();
        applyVerdict('approved', 'P');
      } else if (key === 'f') {
        e.preventDefault();
        applyVerdict('rejected', 'F');
      } else if (key === 'u') {
        e.preventDefault();
        applyVerdict('unsure', 'U');
      } else if (key === ' ') {
        e.preventDefault();
        togglePlay();
      } else if (key === 's') {
        e.preventDefault();
        toggleSlow();
      } else if (/^[1-9]$/.test(key)) {
        e.preventDefault();
        pickReason(Number(key) - 1);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [move, applyVerdict, togglePlay, toggleSlow, pickReason]);

  /* 模擬播放頭：每 100ms 前進 0.1s（慢放 0.5x）；12.25s 循環。 */
  useEffect(() => {
    if (!playing) return;
    const id = window.setInterval(() => {
      setPlaySec((prev) => {
        const next = prev + 0.1 * (slow ? 0.5 : 1);
        return next >= 12.25 ? 0 : next;
      });
    }, 100);
    return () => window.clearInterval(id);
  }, [playing, slow]);

  const flipCheck = (checkId: string) => {
    const key = `${selected.id}:${checkId}`;
    const base = selected.checklist.find((c) => c.id === checkId)?.state ?? 'todo';
    const current = checkOverride[key] ?? base;
    const next = CHECK_STATES[(CHECK_STATES.indexOf(current) + 1) % CHECK_STATES.length];
    setCheckOverride((prev) => ({ ...prev, [key]: next }));
    const item = selected.checklist.find((c) => c.id === checkId);
    pushLog(`清單項「${item?.label ?? checkId}」→ ${checkLabel(next)}`);
  };

  const pendingCount = queue.filter((q) => q.state === 'pending').length;
  const judgedCount = queue.filter((q) => q.state === 'approved' || q.state === 'rejected' || q.state === 'unsure').length;
  const tileColors = selected.contactSheet[2] ?? { colorA: '#7ec8e3', colorB: '#2f6f9f' };
  const timeNow = playSec.toFixed(1).padStart(4, '0');

  return (
    <div className="page">
      <PageHeader
        index={7}
        title="審核中心"
        priorities={['P0-MVP']}
        subtitle="Q0–Q3 四關＋Q1a 音訊技術檢查；VLM 影子預審只記錄建議、不影響流程、不自動放行；鍵盤快速判定（J/K/P/F/U）。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => pushNotice('已觸發 VLM 影子預審 POST /renders/EP07-03/vlm-review（qwen3-vl:8b；mock）')}>
              重跑 VLM 影子預審
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => {
                const next = queue.findIndex((q) => q.state === 'pending');
                if (next >= 0) {
                  selectIndex(next);
                  pushLog(`跳至下一個待審：${queue[next].id}`);
                } else pushNotice('沒有待審項目了');
              }}
            >
              跳到下一個待審
            </button>
            <button type="button" className="btn btn-primary" onClick={() => pushNotice('批量通過僅套用於目前勾選且無 fail／unsure 的項目（mock；影子期 100% 人工複審，不自動放行）')}>
              批量通過（示範）
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <div className="stat-grid stat-grid-4">
        <StatTile label="佇列項目" value={queue.length} hint="多型主體：prompt／render／cut" tone="info" icon="≡" />
        <StatTile label="待審" value={pendingCount} hint="影子期全數人工；unsure 與 fail 一律人工" tone={pendingCount > 0 ? 'warn' : 'ok'} icon="◷" />
        <StatTile label="本機已判定" value={judgedCount} hint="送出帶 expected_version；版本不符回 409" tone="ok" icon="✓" />
        <StatTile label="目前主體" value={selected.gate} hint={`${selected.subjectType} · ${selected.subjectId} · v${selected.version}`} tone="p0mvp" icon="◎" />
      </div>

      <div className="review-layout">
        {/* ── 左：待審佇列＋鍵盤快捷鍵＋操作紀錄 ── */}
        <div className="review-col review-col-left">
          <Panel title="待審佇列" subtitle="左側佇列｜中間播放器／聯絡表｜右側審核清單與模型建議" padded={false}>
            <div className="queue-cards">
              {queue.map((item, i) => (
                <button
                  type="button"
                  key={item.id}
                  className={`queue-card ${i === selectedIndex ? 'is-active' : ''}`}
                  onClick={() => {
                    selectIndex(i);
                    pushLog(`點選佇列：${item.id}`);
                  }}
                  aria-pressed={i === selectedIndex}
                >
                  <div className="queue-card-top">
                    <span className={`gate-chip gate-${item.gate.toLowerCase()}`}>{item.gate}</span>
                    <span className="mono cell-sub">{item.id}</span>
                    <StateBadge state={item.state} label={VERDICT_LABEL[item.state]} />
                  </div>
                  <div className="queue-card-title">{item.title}</div>
                  <div className="queue-card-meta">
                    <span>{item.subjectType} · {item.subjectId}</span>
                    <span className="mono">v{item.version}</span>
                  </div>
                  <div className="queue-card-gates">
                    {item.gates.map((g) => (
                      <Badge key={g} tone={GATE_TONE[g]}>{g}</Badge>
                    ))}
                    {item.vlm && <Badge tone="shadow">VLM 影子</Badge>}
                  </div>
                </button>
              ))}
            </div>
          </Panel>

          <Panel title="鍵盤快捷鍵（可用鍵盤操作示範）" subtitle="焦點在頁面上直接按鍵；在輸入框內不會觸發。">
            <div className="keymap">
              <div className="keymap-row">
                <span className="keymap-keys"><KeyCap>J</KeyCap><KeyCap>K</KeyCap></span>
                <span>上下一項</span>
              </div>
              <div className="keymap-row">
                <span className="keymap-keys"><KeyCap tone="ok">P</KeyCap></span>
                <span>通過（pass）</span>
              </div>
              <div className="keymap-row">
                <span className="keymap-keys"><KeyCap tone="danger">F</KeyCap></span>
                <span>退回（fail）</span>
              </div>
              <div className="keymap-row">
                <span className="keymap-keys"><KeyCap tone="warn">U</KeyCap></span>
                <span>不確定（unsure）</span>
              </div>
              <div className="keymap-row">
                <span className="keymap-keys"><KeyCap>1</KeyCap>–<KeyCap>9</KeyCap></span>
                <span>選原因標籤</span>
              </div>
              <div className="keymap-row">
                <span className="keymap-keys"><KeyCap tone="info">Space</KeyCap></span>
                <span>播放／暫停</span>
              </div>
              <div className="keymap-row">
                <span className="keymap-keys"><KeyCap tone="info">S</KeyCap></span>
                <span>慢放 0.5x</span>
              </div>
            </div>
            <div className="keymap-state">
              <Badge tone={playing ? 'ok' : 'neutral'} dot>
                {playing ? '播放中' : '已暫停'} · {slow ? '0.5x 慢放' : '1.0x'}
              </Badge>
              <span className="mono">00:{timeNow} / 00:12.25</span>
            </div>
          </Panel>

          <Panel title="操作紀錄（mock）" subtitle="最近 12 筆判定與快捷鍵動作">
            {actionLog.length === 0 ? (
              <div className="cell-sub">尚未有操作。試試 J／K 切換、P 通過、F 退回、U 不確定、1–9 選原因、Space 播放、S 慢放。</div>
            ) : (
              <ul className="action-log">
                {actionLog.map((entry, i) => (
                  <li key={`${entry}-${i}`}>{entry}</li>
                ))}
              </ul>
            )}
          </Panel>
        </div>

        {/* ── 中：播放器／聯絡表／Q1a／Q2 音訊項 ── */}
        <div className="review-col review-col-mid">
          <Panel
            title={selected.title}
            subtitle={`subject_type=${selected.subjectType} · subject_id=${selected.subjectId} · expected_version=${selected.version} · 作者 ${selected.authorAgent}（${selected.model}）`}
            actions={
              <div className="inline-tags">
                {selected.gates.map((g) => (
                  <Badge key={g} tone={GATE_TONE[g]}>{g}</Badge>
                ))}
                <StateBadge state={selected.state} label={VERDICT_LABEL[selected.state]} />
              </div>
            }
          >
            {selected.state === 'stale' && (
              <InfoNote tone="danger">
                此判定已失效（stale）：首幀替換會使對應影片與已送判定一併失效，提交判定帶舊 expected_version 會回 409，不沿用舊通過結果。
              </InfoNote>
            )}
            <div className="player">
              <Thumb
                colorA={tileColors.colorA}
                colorB={tileColors.colorB}
                label={`${selected.subjectId} · v${selected.version}（模擬播放器）`}
                sub={selected.subjectType === 'cut' ? '成片 110.25s（9 段）' : selected.subjectType === 'prompt' ? '提示詞（無影片）' : '12.25s · 294 幀 @24fps'}
                aspect="16 / 9"
                badge={playing ? `▶ ${slow ? '0.5x' : '1.0x'}` : '❚❚ 已暫停'}
              />
              <div className="player-bar">
                <button type="button" className="btn btn-sm btn-primary" onClick={togglePlay}>
                  {playing ? '❚❚ 暫停' : '▶ 播放'}
                </button>
                <button type="button" className={`btn btn-sm ${slow ? 'btn-primary' : ''}`} onClick={toggleSlow} aria-pressed={slow}>
                  S 慢放 0.5x
                </button>
                <div className="player-progress">
                  <Progress value={(playSec / 12.25) * 100} tone="info" />
                </div>
                <span className="mono small">00:{timeNow} / 00:12.25</span>
                <button type="button" className="btn btn-sm" onClick={() => pushNotice('已切換至 Whisper 逐句回放（mock：以最終混音對齊，附片段回放供人聽核）')}>
                  台詞回放
                </button>
              </div>
              <div className="player-note">{selected.sampleRateNote}</div>
            </div>

            <h3 className="section-title">聯絡表（contact sheet）· 每段首幀拼圖＋每 2 秒一格</h3>
            <div className="contact-sheet">
              {selected.contactSheet.map((tile) => (
                <div className="contact-tile" key={tile.shotId}>
                  <Thumb colorA={tile.colorA} colorB={tile.colorB} label={tile.shotId} sub={tile.frames} aspect="16 / 9" />
                </div>
              ))}
            </div>
            <div className="cell-sub">一眼看完一集 9 段；每段影片每 2 秒取一格排成一列（0s／2s／4s／6s／8s／10s）。</div>
          </Panel>

          <Panel
            title="Q1a 音訊技術檢查（不擋渲染）"
            subtitle="LUFS（-16 目標）、true peak、靜音段、爆音、時長 ≤ 12.25s；音訊 job 失敗可重試，不自動判退。"
            padded={false}
          >
            {selected.q1a.length === 0 ? (
              <EmptyState icon="♪" title="此主體沒有 Q1a 檢查" description="Q1a 只套用於音訊／混音／影片與成片主體。" />
            ) : (
              <table className="table table-dense">
                <thead>
                  <tr>
                    <th>檢查項</th>
                    <th>量測值</th>
                    <th>目標</th>
                    <th style={{ textAlign: 'right' }}>結果</th>
                  </tr>
                </thead>
                <tbody>
                  {selected.q1a.map((c) => (
                    <tr key={c.label}>
                      <td>{c.label}</td>
                      <td className="mono">{c.measured}</td>
                      <td className="mono muted">{c.target}</td>
                      <td style={{ textAlign: 'right' }}>
                        <StateBadge state={c.state} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <div className="panel-foot-note">
              Q1a 為程式自動檢查，不擋渲染；超標只標疑點並可重試音訊 job，最終由人聽抽樣確認。
            </div>
          </Panel>

          <Panel title="Q2 音訊項（聽感只標疑點，不自動判退）" subtitle="台詞完整、無跳音／截斷、配樂不蓋過對白、對白與口型／畫面同步。">
            {selected.q2Audio.length === 0 ? (
              <EmptyState icon="♪" title="此主體沒有 Q2 音訊項" description="Q2 音訊項套用於影片與成片。" />
            ) : (
              <div className="audio-items">
                {selected.q2Audio.map((a) => (
                  <div className="audio-item" key={a.label}>
                    <div className="audio-item-head">
                      <span className="cell-strong">{a.label}</span>
                      <StateBadge state={a.state} />
                    </div>
                    <div className="cell-sub">{a.note}</div>
                  </div>
                ))}
              </div>
            )}
            <InfoNote tone="warn">
              VLM／Whisper 只標疑點，聽感項不自動判退，抽樣人聽；兒童英語片不讓正確字幕掩蓋錯誤示範。
            </InfoNote>
          </Panel>
        </div>

        {/* ── 右：審核清單＋判定＋VLM 影子＋原因標籤 ── */}
        <div className="review-col review-col-right">
          <Panel
            title="判定（POST /reviews/{id}/verdict）"
            subtitle={`${selected.subjectType} · ${selected.subjectId} · expected_version ${selected.version}`}
          >
            <ActionRow>
              <button type="button" className="btn btn-primary" onClick={() => applyVerdict('approved', 'P')}>
                P 通過
              </button>
              <button type="button" className="btn btn-danger" onClick={() => applyVerdict('rejected', 'F')}>
                F 退回
              </button>
              <button type="button" className="btn" onClick={() => applyVerdict('unsure', 'U')}>
                U 不確定
              </button>
            </ActionRow>
            <div className="verdict-state">
              <span className="health-key">目前判定</span>
              <StateBadge state={selected.state} label={VERDICT_LABEL[selected.state]} />
              {reasonIdx !== null && (
                <Badge tone="warn">原因：{selected.reasonTags[reasonIdx]}</Badge>
              )}
            </div>
            <InfoNote tone="info">
              審核紀錄為多型主體（prompt／render／cut）；提交必帶受審版本與 expected_version，版本不符回 409；同一模型／agent 不得自審自己寫的提示詞或生成的版本。
            </InfoNote>
          </Panel>

          <Panel
            title="審核清單（Q2／Q3／Q0）"
            subtitle="點項目按鈕可循環狀態：pass → fail → unsure → pass-flagged → 未檢查（mock）"
            actions={<Badge tone="shadow">VLM 僅建議</Badge>}
          >
            {selected.checklist.length === 0 ? (
              <EmptyState icon="⊘" title="此項目沒有可審清單" description="已失效（stale）的項目不沿用舊判定，請重跑版本。" />
            ) : (
              <div className="checklist">
                {selected.checklist.map((c) => {
                  const key = `${selected.id}:${c.id}`;
                  const state = checkOverride[key] ?? c.state;
                  return (
                    <div className={`checklist-item check-${state}`} key={c.id}>
                      <div className="checklist-text">{c.label}</div>
                      <button type="button" className={`btn btn-sm tone-btn-${checkTone(state)}`} onClick={() => flipCheck(c.id)} title="點擊循環狀態">
                        {checkLabel(state)}
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
            <div className="cell-sub">
              Ollie QA 清單：每個角色恰好一個；外觀符合角色卡（Ollie 黃色＋頭頂一撮毛＋青綠圍巾；Pinch 藍白條紋螺殼；Stella 五角橘色海星）；無文字／縫線；無臉部融化、多肢、風格突變。
            </div>
          </Panel>

          <Panel
            title="VLM 影子預審建議與證據"
            subtitle="嚴格 JSON：逐項 pass／fail／unsure、原因標籤、時間碼、證據、信心；記錄 provider、model、request_id。"
            actions={<Badge tone="shadow">影子模式</Badge>}
          >
            {selected.vlm === null ? (
              <EmptyState icon="◌" title="此主體沒有 VLM 影子預審" description="Q0／Q3 或舊版本不經 VLM 預審；可於右上角重跑（mock）。" />
            ) : (
              <>
                <div className="vlm-head">
                  <div className="kv-grid kv-single">
                    <div className="kv">
                      <span className="kv-key">provider / model</span>
                      <span className="kv-val">{selected.vlm.provider} · <span className="mono">{selected.vlm.model}</span></span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">request_id</span>
                      <span className="kv-val mono">{selected.vlm.requestId}</span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">建議 verdict</span>
                      <span className="kv-val">
                        <StateBadge state={selected.vlm.verdict} /> <Badge tone="shadow">僅建議，不自動放行</Badge>
                      </span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">信心／時間碼</span>
                      <span className="kv-val mono">
                        {Math.round(selected.vlm.confidence * 100)}% · {selected.vlm.timecode}
                      </span>
                    </div>
                  </div>
                </div>
                <div className="vlm-confidence">
                  <Progress value={selected.vlm.confidence * 100} tone={selected.vlm.confidence < 0.7 ? 'warn' : 'ok'} label={`信心 ${Math.round(selected.vlm.confidence * 100)}%`} />
                </div>
                <h3 className="section-title">證據</h3>
                <ul className="evidence-list">
                  {selected.vlm.evidence.map((e) => (
                    <li key={e}>{e}</li>
                  ))}
                </ul>
                <InfoNote tone="warn">{selected.vlm.note}</InfoNote>
              </>
            )}
          </Panel>

          <Panel title="原因標籤（數字鍵 1–9）" subtitle={selected.reasonTags.length === 0 ? '此主體沒有原因標籤' : '按下數字鍵可選取；退回時一併送出'}>
            {selected.reasonTags.length === 0 ? (
              <EmptyState icon="#" title="無原因標籤" />
            ) : (
              <div className="reason-tags">
                {selected.reasonTags.map((tag, i) => (
                  <button
                    type="button"
                    key={tag}
                    className={`reason-tag ${reasonIdx === i ? 'is-active' : ''}`}
                    onClick={() => pickReason(i)}
                  >
                    <span className="reason-num">{i + 1}</span>
                    {tag}
                  </button>
                ))}
              </div>
            )}
          </Panel>

          <Panel title="審核關卡提醒" subtitle="Q0 擋渲染；Q1／Q1a 不擋；Q2 不擋；Q3 只擋交付。">
            <ul className="plain-list">
              <li><Badge tone="p0mvp">Q0</Badge> 來源憑證、結構校驗、時間軸到 12.25 秒；external_dub 加驗聲音卡同意。</li>
              <li><Badge tone="info">Q1 / Q1a</Badge> 解析度、294 幀、12.25 秒、音軌存在、無黑幀／凍幀；LUFS／true peak／靜音／爆音／時長。</li>
              <li><Badge tone="shadow">Q2</Badge> 內容審核（VLM 影子預審＋人）；影子期全數人工；抽查預設 10%（初期 100%）。</li>
              <li><Badge tone="warn">Q3</Badge> 整集成片（綁 cut 版本）：字幕對齊、台詞核對、無跳音、節奏、配樂／片頭尾。</li>
            </ul>
            <ActionRow>
              <button type="button" className="btn btn-sm" onClick={() => onNavigate('episode')}>
                回集數詳情 →
              </button>
              <button type="button" className="btn btn-sm" onClick={() => onNavigate('timeline')}>
                剪輯時間線 →
              </button>
            </ActionRow>
          </Panel>
        </div>
      </div>
    </div>
  );
}
