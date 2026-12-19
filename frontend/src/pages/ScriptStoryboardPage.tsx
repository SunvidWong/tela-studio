import { useState } from 'react';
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
} from '../components/ui';
import {
  EP07_BEATS,
  EP07_RULE_CHECKS,
  EP07_SCRIPT_TEXT,
  EP07_SCRIPT_VERSIONS,
  EP07_SHOTS,
  FPS,
  SHOT_FRAMES,
} from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { Beat, RuleCheck, ScriptVersion } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveScriptStoryboardPage } from './live/LiveScriptStoryboardPage';

type TabId = 'editor' | 'beats' | 'rules' | 'versions';

export function ScriptStoryboardPage(props: PageProps) {
  return api.mode === 'live' ? <LiveScriptStoryboardPage {...props} /> : <MockScriptStoryboardPage {...props} />;
}

function MockScriptStoryboardPage({ onNavigate }: PageProps) {
  const [tab, setTab] = useState<TabId>('beats');
  const [script, setScript] = useState(EP07_SCRIPT_TEXT);
  const [shotFilter, setShotFilter] = useState<'all' | string>('all');
  const [lastCheck, setLastCheck] = useState<string | null>(null);
  const [notice, pushNotice] = useNotice();

  const failCount = EP07_RULE_CHECKS.filter((r) => r.state === 'fail').length;
  const passCount = EP07_RULE_CHECKS.filter((r) => r.state === 'pass').length;
  const beats = shotFilter === 'all' ? EP07_BEATS : EP07_BEATS.filter((b) => b.shotId === shotFilter);

  const runValidate = () => {
    const msg = `規則校驗完成：${passCount} 通過 / ${failCount} 錯誤（段 6 第 2 拍含禁用詞「鏡子」）`;
    setLastCheck(msg);
    pushNotice(`${msg}（mock POST /episodes/EP07/script:validate）`);
  };

  const beatColumns: Column<Beat>[] = [
    {
      key: 'shot',
      header: '段／拍',
      nowrap: true,
      render: (b) => (
        <div>
          <div className="mono cell-strong">{b.shotId}</div>
          <div className="cell-sub">第 {b.index} 拍</div>
        </div>
      ),
    },
    {
      key: 'frames',
      header: '起訖幀（段內）',
      nowrap: true,
      render: (b) => (
        <div>
          <span className="mono">
            {b.startFrame} → {b.endFrame}
          </span>
          <div className="cell-sub">{((b.endFrame - b.startFrame) / FPS).toFixed(2)}s</div>
        </div>
      ),
    },
    {
      key: 'chars',
      header: '在場角色',
      render: (b) => (
        <div className="inline-tags">
          {b.characters.map((c) => (
            <Badge key={c} tone={c === 'ollie' ? 'p0mvp' : c === 'pinch' ? 'info' : 'p1'}>
              {c}
            </Badge>
          ))}
        </div>
      ),
    },
    {
      key: 'action',
      header: '繁中動作／鏡位',
      render: (b) => (
        <div>
          <div>{b.actionZh}</div>
          <div className={`cell-sub ${b.cameraZh.includes('鏡子') ? 'text-danger' : ''}`}>{b.cameraZh}</div>
        </div>
      ),
    },
    {
      key: 'line',
      header: '英文台詞原文（字幕唯一原文）',
      render: (b) => (
        <div>
          <div className="dialogue-en">
            “{b.lineEn}” {b.isTarget && <Badge tone="warn">目標句</Badge>}
          </div>
          <div className="cell-sub">說話者：{b.speaker}</div>
        </div>
      ),
    },
    {
      key: 'gloss',
      header: '繁中釋義（不送配音）',
      render: (b) => <span className="muted-zh">{b.glossZh}</span>,
    },
  ];

  const ruleColumns: Column<RuleCheck>[] = [
    { key: 'rule', header: '規則', render: (r) => <span className="cell-strong">{r.rule}</span> },
    { key: 'scope', header: '範圍', render: (r) => <span className="mono small">{r.scope}</span> },
    { key: 'state', header: '結果', render: (r) => <StateBadge state={r.state} /> },
    { key: 'detail', header: '說明', render: (r) => <span>{r.detail}</span> },
  ];

  const versionColumns: Column<ScriptVersion>[] = [
    { key: 'v', header: '版本', render: (v) => <span className="mono cell-strong">v{v.version}</span> },
    { key: 'author', header: '作者', render: (v) => <span>{v.author}</span> },
    { key: 'at', header: '時間', render: (v) => <span className="mono small">{v.at}</span> },
    {
      key: 'state',
      header: '狀態',
      render: (v) =>
        v.frozen ? (
          <div className="inline-tags">
            <Badge tone="ok">不可變已凍結</Badge>
            {v.version === 4 && <Badge tone="warn">目前編輯中</Badge>}
          </div>
        ) : (
          <Badge tone="warn">草稿（可回滾）</Badge>
        ),
    },
    {
      key: 'note',
      header: '變更摘要（diff 指示）',
      render: (v) => (
        <div>
          <div>{v.note}</div>
          <ul className="diff-list">
            {v.changes.map((c) => (
              <li key={c}>
                <span className="diff-plus">+</span> {c}
              </li>
            ))}
          </ul>
        </div>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={3}
        title="劇本與分鏡"
        priorities={['P0-MVP']}
        subtitle="EP07 Colors All Around · 英文台詞是字幕與核對的唯一原文；繁中釋義另欄、不送配音。"
        actions={
          <>
            <button type="button" className="btn" onClick={runValidate}>
              ▶ 規則校驗
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已呼叫 script.generate：qwen3.8:27b（本地 Ollama）產出結構化分鏡 JSON（mock）')}>
              ✦ 模型生成（script.generate）
            </button>
            <button type="button" className="btn btn-primary" onClick={() => pushNotice('已確認定稿並存為不可變版本 v5（mock）；prompt_task.opened 預警已發送 2 張工單')}>
              確認定稿
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <div className="stat-grid stat-grid-4">
        <StatTile label="段落 × 拍" value={`${EP07_SHOTS.length} 段 / ${EP07_BEATS.length} 拍`} hint={`每段 ${SHOT_FRAMES} 幀 @ ${FPS}fps = 12.25s`} tone="info" icon="#" />
        <StatTile label="規則校驗" value={`${passCount} 通過 / ${failCount} 錯誤`} hint="沿用 build_episodes.py --check 可配置規則集" tone={failCount > 0 ? 'warn' : 'ok'} icon="✓" />
        <StatTile label="目標句" value="4 句" hint="What color is it? ×3、It's yellow! ×2、It's blue! ×2、It's red! ×2" tone="ok" icon="★" />
        <StatTile label="提示詞工單預警" value="2 張待領" hint="prompt_task.opened：EP07-03（lease 中）、EP07-04（open）" tone="warn" icon="⌘" onClick={() => onNavigate('prompts')} />
      </div>

      <Tabs
        items={[
          { id: 'beats', label: '分鏡表（段 × 拍）', count: EP07_BEATS.length },
          { id: 'editor', label: '劇本編輯' },
          { id: 'rules', label: '規則校驗', count: `${passCount}/${EP07_RULE_CHECKS.length}` },
          { id: 'versions', label: '版本與 diff', count: EP07_SCRIPT_VERSIONS.length },
        ]}
        active={tab}
        onChange={(id) => setTab(id as TabId)}
      />

      {tab === 'beats' && (
        <>
          <Panel
            title="分鏡表 · EP07"
            subtitle="每拍記錄起訖幀、在場角色、繁中動作與鏡位、英文台詞原文與說話者、繁中釋義。"
            padded={false}
            actions={
              <div className="chip-row">
                <button type="button" className={`chip ${shotFilter === 'all' ? 'is-active' : ''}`} onClick={() => setShotFilter('all')}>
                  全部 9 段
                </button>
                {EP07_SHOTS.map((s) => (
                  <button
                    key={s.id}
                    type="button"
                    className={`chip ${shotFilter === s.id ? 'is-active' : ''}`}
                    onClick={() => setShotFilter(s.id)}
                    title={s.title}
                  >
                    {s.id.replace('EP07-', 'S')}
                  </button>
                ))}
              </div>
            }
          >
            <Table columns={beatColumns} rows={beats} rowKey={(b) => b.id} dense />
            <div className="panel-foot-note">
              時間軸規則：每段拍起訖幀必須連續覆蓋 0 → 294 幀（12.25 秒），不是 12 秒；目前 9 段皆符合，唯段 6 鏡位描述含禁用詞「鏡子」待改。
            </div>
          </Panel>
        </>
      )}

      {tab === 'editor' && (
        <div className="grid-2 grid-aside">
          <Panel
            title="劇本編輯器（PUT /episodes/EP07/script）"
            subtitle="人寫／模型生成／匯入三種來源；存檔帶 expected_version 樂觀鎖，舊版永不覆蓋。"
            actions={
              <div className="inline-tags">
                <Badge tone="warn">草稿 v4（expected_version 4）</Badge>
                <Badge tone="neutral">字元 {script.length}</Badge>
              </div>
            }
          >
            <textarea
              className="editor-area mono"
              value={script}
              onChange={(e) => setScript(e.target.value)}
              rows={18}
              spellCheck={false}
              aria-label="劇本編輯器"
            />
            <ActionRow>
              <button type="button" className="btn" onClick={runValidate}>
                校驗（script:validate）
              </button>
              <button type="button" className="btn" onClick={() => setScript(EP07_SCRIPT_TEXT)}>
                還原為 v4
              </button>
              <button type="button" className="btn btn-primary" onClick={() => pushNotice(`已儲存劇本草稿（mock PUT /episodes/EP07/script，expected_version 4 → 5，${script.length} 字元）`)}>
                儲存草稿
              </button>
            </ActionRow>
            {lastCheck && <InfoNote tone={failCount > 0 ? 'warn' : 'ok'}>{lastCheck}</InfoNote>}
          </Panel>

          <Panel title="來源與規則" subtitle="三種來源：人寫、LLM script.generate（本地優先）、rea-video 逆向分析匯入。">
            <div className="kv-grid kv-single">
              <div className="kv">
                <span className="kv-key">預設生成模型</span>
                <span className="kv-val">Ollama qwen3.8:27b（候選：qwen4:35b-a3b、qwen3.5:27b；正式對照不用 uncensored）</span>
              </div>
              <div className="kv">
                <span className="kv-key">重試策略</span>
                <span className="kv-val">規則校驗錯誤帶回模型重試最多 2 次，仍錯 → 人工</span>
              </div>
              <div className="kv">
                <span className="kv-key">版本策略</span>
                <span className="kv-val">確認定稿後存不可變版本；可回滾；diff 指示見「版本與 diff」分頁</span>
              </div>
              <div className="kv">
                <span className="kv-key">目標句去重</span>
                <span className="kv-val">EP05：I brush my teeth.／I eat breakfast.；EP06：Look at the lion!／It is big.</span>
              </div>
            </div>
            <div className="list-divider" />
            <h3 className="section-title">目前校驗狀態</h3>
            {EP07_RULE_CHECKS.map((r) => (
              <div className="check-row" key={r.id}>
                <StateBadge state={r.state} />
                <span className="check-label">{r.rule}</span>
                <span className="cell-sub">{r.scope}</span>
              </div>
            ))}
            <InfoNote tone="warn">
              EP08 目前受阻在「劇本分鏡」階段（規則校驗 1 錯誤）；修正後才進入提示詞工單。
            </InfoNote>
          </Panel>
        </div>
      )}

      {tab === 'rules' && (
        <Panel
          title="規則校驗結果（POST /episodes/EP07/script:validate）"
          subtitle="可配置規則集；錯誤帶回模型重試最多 2 次；人工確認後凍結版本。"
          padded={false}
          actions={
            <button type="button" className="btn btn-sm" onClick={runValidate}>
              重新校驗
            </button>
          }
        >
          <Table columns={ruleColumns} rows={EP07_RULE_CHECKS} rowKey={(r) => r.id} dense />
          <div className="panel-foot-note">
            校驗結果：{passCount} 通過 / {failCount} 錯誤。失敗項目：段 6 第 2 拍（b6-2）鏡位描述含「鏡子」→ 請改成不含禁用詞的動作描述後重跑。
          </div>
        </Panel>
      )}

      {tab === 'versions' && (
        <>
          <Panel title="版本歷史與 diff 指示" subtitle="每次確認定稿都是新版本，舊版永不覆蓋；可回滾。" padded={false}>
            <Table columns={versionColumns} rows={EP07_SCRIPT_VERSIONS} rowKey={(v) => String(v.version)} />
          </Panel>
          <Panel title="v3 → v4 diff 摘要" subtitle="Markdown 表格只是顯示；真正資料是分鏡 JSON（英文台詞為唯一原文）。">
            {EP07_SCRIPT_VERSIONS[0].changes.length === 0 ? (
              <EmptyState title="沒有差異" />
            ) : (
              <div className="diff-grid">
                <div className="diff-col diff-removed">
                  <div className="diff-col-title">v3（已凍結）</div>
                  <ul className="diff-list">
                    <li>
                      <span className="diff-minus">−</span> 段 4 第 2 拍：Pinch 說 “It's blue!”
                    </li>
                    <li>
                      <span className="diff-minus">−</span> 段 9 第 2 拍：Ollie 說 “Colors are fun!”
                    </li>
                    <li>
                      <span className="diff-minus">−</span> 段 2 第 1 拍：未標記目標句
                    </li>
                  </ul>
                </div>
                <div className="diff-col diff-added">
                  <div className="diff-col-title">v4（目前）</div>
                  <ul className="diff-list">
                    {EP07_SCRIPT_VERSIONS[0].changes.map((c) => (
                      <li key={c}>
                        <span className="diff-plus">+</span> {c}
                      </li>
                    ))}
                  </ul>
                </div>
              </div>
            )}
            <ActionRow>
              <button type="button" className="btn" onClick={() => pushNotice('已建立回滾草稿：以 v3 為基礎（mock；原 v4 仍保留）')}>
                回滾到 v3（建立新草稿）
              </button>
              <button type="button" className="btn" onClick={() => onNavigate('prompts')}>
                前往提示詞工坊 →
              </button>
            </ActionRow>
          </Panel>
        </>
      )}
    </div>
  );
}
