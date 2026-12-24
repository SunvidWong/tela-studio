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
  Tabs,
  type Column,
} from '../components/ui';
import {
  LOCAL_MODELS,
  MODEL_ROUTES,
  ONLINE_PROVIDERS,
  OUTBOUND_WHITELIST,
  USAGE_ENTRIES,
} from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { LocalModel, ModelRoute, OutboundWhitelist, UsageEntry } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveModelsRoutesPage } from './live/LiveModelsRoutesPage';

const DAILY_CAP_USD = 5;
const DAILY_USED_USD = 1.84;
const PREAUTH_USD = 0.12;

export function ModelsRoutesPage(props: PageProps) {
  return api.mode === 'live' ? <LiveModelsRoutesPage {...props} /> : <MockModelsRoutesPage {...props} />;
}

function MockModelsRoutesPage(_props: PageProps) {
  const [models, setModels] = useState<LocalModel[]>(LOCAL_MODELS.map((m) => ({ ...m })));
  const [routes, setRoutes] = useState<ModelRoute[]>(MODEL_ROUTES.map((r) => ({ ...r })));
  const [whitelist, setWhitelist] = useState<OutboundWhitelist[]>(OUTBOUND_WHITELIST.map((w) => ({ ...w })));
  const [tab, setTab] = useState<'models' | 'routes' | 'usage'>('routes');
  const [notice, pushNotice] = useNotice();

  const patchRoute = (task: string, patch: Partial<ModelRoute>) => {
    setRoutes((list) => list.map((r) => (r.task === task ? { ...r, ...patch } : r)));
  };

  const toggleLocalOnly = (r: ModelRoute) => {
    const next = !r.localOnly;
    patchRoute(r.task, { localOnly: next, outboundAllowed: next ? false : r.outboundAllowed });
    pushNotice(
      next
        ? `${r.task}：local_only 開啟（優先於任何備援；線上外送一併關閉）`
        : `${r.task}：local_only 關閉（線上備援需外送白名單與預算；降級會發 model.downgraded 事件）`,
    );
  };

  const toggleOutbound = (r: ModelRoute) => {
    if (r.localOnly) {
      pushNotice(`${r.task}：local_only 開啟中，禁止外送；請先關閉 local_only（mock）`);
      return;
    }
    patchRoute(r.task, { outboundAllowed: !r.outboundAllowed });
    pushNotice(`${r.task}：外送白名單 → ${!r.outboundAllowed ? '開啟' : '關閉'}（per-series＋per-資料類型；外送前 UI 顯示提示，mock）`);
  };

  const toggleModel = (m: LocalModel) => {
    if (m.state === 'loaded') {
      setModels((list) => list.map((x) => (x.id === m.id ? { ...x, state: 'unloaded' } : x)));
      pushNotice(`已卸載 ${m.name}（mock；同時只常駐一個大文字模型；keep_alive 到期或主動卸載）`);
    } else {
      setModels((list) =>
        list.map((x) => {
          if (x.id === m.id) return { ...x, state: 'loaded' };
          return x.role.includes('VLM') || x.role.includes('fallback') ? x : { ...x, state: 'unloaded' };
        }),
      );
      pushNotice(`已預載 ${m.name}（mock；Ollama keep_alive=${m.keepAlive}、num_ctx 限 32K–64K；同卡只常駐一個大文字模型）`);
    }
  };

  const totalRouteUsed = routes.reduce((sum, r) => sum + r.usedUsd, 0);
  const dailyPct = Math.round((DAILY_USED_USD / DAILY_CAP_USD) * 100);

  const modelColumns: Column<LocalModel>[] = [
    {
      key: 'name',
      header: '模型',
      render: (m) => (
        <div>
          <div className="cell-strong mono">{m.name}</div>
          <div className="cell-sub">{m.role}</div>
        </div>
      ),
    },
    { key: 'params', header: '參數', render: (m) => <span className="mono small">{m.params}</span> },
    { key: 'vram', header: 'VRAM', render: (m) => <span className="mono small">{m.vram}</span> },
    { key: 'ctx', header: 'num_ctx', render: (m) => <span className="mono small">{m.ctx}</span> },
    { key: 'state', header: '狀態', render: (m) => <StateBadge state={m.state} /> },
    { key: 'keep', header: 'keep_alive', render: (m) => <span className="mono small">{m.keepAlive}</span> },
    { key: 'note', header: '備註', render: (m) => <span className="cell-sub">{m.note}</span> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (m) => (
        <div className="inline-btns">
          <button type="button" className="btn btn-sm" onClick={() => toggleModel(m)}>
            {m.state === 'loaded' ? '卸載' : '預載'}
          </button>
          <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已量測 ${m.name}：峰值 VRAM ${m.vram}、P95 延遲待回報（mock）`)}>
            量測
          </button>
        </div>
      ),
    },
  ];

  const routeColumns: Column<ModelRoute>[] = [
    {
      key: 'task',
      header: '任務',
      render: (r) => (
        <div>
          <div className="cell-strong">{r.label}</div>
          <div className="mono cell-sub">{r.task}</div>
        </div>
      ),
    },
    {
      key: 'primary',
      header: '主要（本地優先）',
      render: (r) => (
        <div>
          <div className="mono">{r.primary}</div>
          <div className="cell-sub">snapshot：{r.snapshot}</div>
        </div>
      ),
    },
    {
      key: 'fallback',
      header: '備援',
      render: (r) => (
        <div>
          <div className={r.localOnly ? 'muted strikethrough' : ''}>{r.fallback}</div>
          <div className="cell-sub">{r.localOnly ? 'local_only 開啟：備援停用' : `白名單：${r.dataTypes.join('、')}`}</div>
        </div>
      ),
    },
    {
      key: 'localOnly',
      header: 'local_only',
      render: (r) => (
        <button
          type="button"
          className={`toggle ${r.localOnly ? 'is-on' : ''}`}
          onClick={() => toggleLocalOnly(r)}
          aria-pressed={r.localOnly}
          title="local_only 必須優先於任何備援"
        >
          <span className="toggle-knob" />
          {r.localOnly ? '開' : '關'}
        </button>
      ),
    },
    {
      key: 'budget',
      header: '預算（日上限）',
      width: '170px',
      render: (r) => (
        <div>
          <Progress value={(r.usedUsd / r.dailyCapUsd) * 100} tone={r.usedUsd / r.dailyCapUsd > 0.8 ? 'warn' : 'info'} />
          <div className="cell-sub mono">
            ${r.usedUsd.toFixed(2)} / ${r.dailyCapUsd.toFixed(2)}
          </div>
        </div>
      ),
    },
    {
      key: 'outbound',
      header: '外送白名單',
      render: (r) => (
        <div>
          <button type="button" className={`toggle ${r.outboundAllowed ? 'is-on' : ''}`} onClick={() => toggleOutbound(r)} aria-pressed={r.outboundAllowed}>
            <span className="toggle-knob" />
            {r.outboundAllowed ? '允許' : '關閉'}
          </button>
          <div className="cell-sub">{r.dataTypes.join('、')}</div>
        </div>
      ),
    },
  ];

  const usageColumns: Column<UsageEntry>[] = [
    { key: 'at', header: '時間', render: (u) => <span className="mono small">{u.at}</span> },
    { key: 'id', header: 'provider_call', render: (u) => <span className="mono">{u.id}</span> },
    {
      key: 'provider',
      header: 'provider / model',
      render: (u) => (
        <div>
          <div className="cell-strong">{u.provider}</div>
          <div className="cell-sub mono">{u.model}</div>
        </div>
      ),
    },
    { key: 'task', header: 'task', render: (u) => <span className="mono small">{u.task}</span> },
    { key: 'units', header: '用量', render: (u) => <span>{u.units}</span> },
    { key: 'cost', header: '成本', align: 'right', render: (u) => <span className="mono">${u.costUsd.toFixed(2)}</span> },
    { key: 'outbound', header: '外送資料', render: (u) => <span>{u.outbound}</span> },
    { key: 'snapshot', header: 'model_snapshot', render: (u) => <span className="mono small">{u.snapshot}</span> },
    { key: 'status', header: '狀態', render: (u) => <StateBadge state={u.status} /> },
  ];

  const outboundColumns: Column<OutboundWhitelist>[] = [
    { key: 'series', header: '系列', render: (w) => <span className="cell-strong">{w.series}</span> },
    { key: 'text', header: '文字', render: (w) => <Badge tone={w.text ? 'ok' : 'muted'}>{w.text ? '允許' : '關閉'}</Badge> },
    { key: 'first', header: '首幀', render: (w) => <Badge tone={w.firstFrame ? 'ok' : 'muted'}>{w.firstFrame ? '允許' : '關閉'}</Badge> },
    { key: 'frames', header: '抽幀', render: (w) => <Badge tone={w.sampledFrames ? 'ok' : 'muted'}>{w.sampledFrames ? '允許' : '關閉'}</Badge> },
    { key: 'clip', header: '短片', render: (w) => <Badge tone={w.shortClip ? 'ok' : 'muted'}>{w.shortClip ? '允許' : '關閉'}</Badge> },
    { key: 'audio', header: '音軌', render: (w) => <Badge tone={w.audioTrack ? 'ok' : 'muted'}>{w.audioTrack ? '允許' : '關閉'}</Badge> },
    { key: 'agent', header: '傳給外部 agent 的工單', render: (w) => <Badge tone={w.agentPrompt ? 'ok' : 'muted'}>{w.agentPrompt ? '允許' : '關閉'}</Badge> },
    {
      key: 'op',
      header: '',
      align: 'right',
      render: (w) => (
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => {
            setWhitelist((list) => list.map((x) => (x.series === w.series ? { ...x, sampledFrames: !x.sampledFrames, shortClip: !x.shortClip } : x)));
            pushNotice(`${w.series} 外送白名單已切換抽幀／短片（mock；外送前 UI 會顯示提示，變更需 admin scope）`);
          }}
        >
          切換抽幀／短片
        </button>
      ),
    },
  ];

  return (
    <div className="page">
      <PageHeader
        index={12}
        title="模型與路由"
        priorities={['P0-MVP']}
        subtitle="本地 Ollama（local_only 優先）與線上 provider；per-task 路由、外送白名單、成本預扣與 provider_call 用量帳本。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => pushNotice('已測試供應商連線：ollama 127.0.0.1:11434 200 OK、OpenAI-compatible 200 OK、DashScope 200 OK（mock）')}>
              測試供應商連線
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已新增供應商草稿（mock POST /providers；金鑰存 D:\\TelaStudio\\secrets，介面遮罩，不入庫、不進 log）')}>
              ＋ 新增供應商
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('已釋放 Ollama 大文字模型（keep_alive=0），VLM 保留（mock）')}>
              卸載大文字模型
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />

      <div className="stat-grid stat-grid-4">
        <StatTile label="今日預算（單日上限）" value={`$${DAILY_USED_USD.toFixed(2)} / $${DAILY_CAP_USD.toFixed(2)}`} hint={`已用 ${dailyPct}% · 預扣中 $${PREAUTH_USD.toFixed(2)}（呼叫前預扣、完成後結算退差）`} tone={dailyPct > 80 ? 'danger' : 'warn'} icon="$" />
        <StatTile label="路由用量合計" value={`$${totalRouteUsed.toFixed(2)}`} hint="provider_call：token／秒／次計費（含音樂、TTS、Dubbing）" tone="info" icon="Σ" />
        <StatTile label="local_only 路由" value={`${routes.filter((r) => r.localOnly).length} / ${routes.length}`} hint="local_only 必須優先於任何備援；離線模式仍可完整運作" tone="p0mvp" icon="⛨" />
        <StatTile label="啟用中的線上 provider" value={`${ONLINE_PROVIDERS.filter((p) => p.status === 'online').length} 個`} hint="MVP：OpenAI-compatible＋DashScope Qwen3.8-Omni-Flash；Gemini／Anthropic 列 P1" tone="online" icon="☁" />
      </div>

      {dailyPct > 30 && (
        <InfoNote tone="warn">
          預算提醒：單日已用 ${DAILY_USED_USD.toFixed(2)}（{dailyPct}%）；超限時拒絕或降級到本地／人工，並發 <span className="mono">budget.exceeded</span> 事件。單集成本上限另有 $0.80 檢查。
        </InfoNote>
      )}

      <Tabs
        items={[
          { id: 'routes', label: 'per-task 路由表', count: routes.length },
          { id: 'models', label: '本地 Ollama 與線上 provider', count: models.length + ONLINE_PROVIDERS.length },
          { id: 'usage', label: '用量帳本 provider_call', count: USAGE_ENTRIES.length },
        ]}
        active={tab}
        onChange={(id) => setTab(id as typeof tab)}
      />

      {tab === 'routes' && (
        <>
          <Panel
            title="per-task 路由表（GET／PATCH /model-routes）"
            subtitle="每個任務獨立路由；local_only 優先於任何備援；呼叫前預扣成本上限、逐次核對資料外送白名單；路由不得靜默換模型（降級發 model.downgraded）。"
            padded={false}
          >
            <Table columns={routeColumns} rows={routes} rowKey={(r) => r.task} />
            <div className="panel-foot-note">
              路由設定版本化（GET/POST /model-routes/{'{task}'}）；VLM 與文字分開路由、分開評測；promoted 的訓練 Skill 可被路由與提示詞引用。
            </div>
          </Panel>

          <Panel
            title="外送白名單（per-series × per-資料類型）"
            subtitle="外送前 UI 顯示提示；DashScope／國際區資料出境與 MiniMax／Ollie 內容合規需注意。"
            padded={false}
          >
            <Table columns={outboundColumns} rows={whitelist} rowKey={(w) => w.series} dense />
          </Panel>
        </>
      )}

      {tab === 'models' && (
        <>
          <Panel
            title="本地 Ollama 模型（RTX 6000D）"
            subtitle="同時只常駐一個大文字模型；num_ctx 先限 32K–64K（KV cache 會爆，不預設 1M）；keep_alive 設短；4-bit／8-bit 都測。"
            padded={false}
          >
            <Table columns={modelColumns} rows={models} rowKey={(m) => m.id} />
          </Panel>

          <Panel title="線上 provider（MVP 最小集合 → 上線版擴充）" subtitle="金鑰存 D:\TelaStudio\secrets（ACL 限制）或環境變數；介面遮罩顯示，不寫入 DB／log。">
            <div className="provider-grid">
              {ONLINE_PROVIDERS.map((p) => (
                <div className={`provider-card provider-${p.status}`} key={p.id}>
                  <div className="provider-head">
                    <div>
                      <div className="cell-strong">{p.name}</div>
                      <div className="cell-sub">{p.kind}</div>
                    </div>
                    <div className="inline-tags">
                      <Badge tone={p.priority === 'MVP' ? 'p0mvp' : 'p1'}>{p.priority}</Badge>
                      <StateBadge state={p.status} />
                    </div>
                  </div>
                  <div className="kv-grid kv-single">
                    <div className="kv">
                      <span className="kv-key">計價</span>
                      <span className="kv-val">{p.pricing}</span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">API key（遮罩）</span>
                      <span className="kv-val mono">{p.apiKeyMasked}</span>
                    </div>
                    <div className="kv">
                      <span className="kv-key">模型</span>
                      <span className="kv-val mono">{p.models.join('、')}</span>
                    </div>
                  </div>
                  <div className="cell-sub">{p.outboundNote}</div>
                  <ActionRow>
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={p.status === 'disabled'}
                      onClick={() => pushNotice(`已測試 ${p.name}：連線正常、模型清單可用、回傳版本快照（mock POST /providers/${p.id}/test）`)}
                    >
                      測試連線
                    </button>
                    <button type="button" className="btn btn-sm" disabled={p.status === 'disabled'} onClick={() => pushNotice(`已開啟 ${p.name} 金鑰遮罩設定（mock；金鑰不落 DB／log，不放 C:）`)}>
                      設定金鑰
                    </button>
                  </ActionRow>
                </div>
              ))}
            </div>
            <InfoNote tone="info">
              Anthropic／Google Gemini 原生 adapter 與 Gemini 整集第二意見列 P1；MVP 線上只走 OpenAI-compatible 通用 adapter（涵蓋 DashScope 相容模式）＋DashScope Qwen3.8-Omni-Flash 短片預審。
            </InfoNote>
          </Panel>
        </>
      )}

      {tab === 'usage' && (
        <>
          <Panel
            title="用量帳本（GET /usage，provider_call 泛化帳本）"
            subtitle="provider、model、model_snapshot、request_id、tokens／秒／次、外送資料類型與內容雜湊、預扣／結算成本、延遲、狀態。"
            padded={false}
          >
            <Table columns={usageColumns} rows={USAGE_ENTRIES} rowKey={(u) => u.id} dense />
            <div className="panel-foot-note">
              同 key 同內容重送回原結果；逾時先對帳再重試；超限拒絕或降級（local／人工），並發 budget.exceeded 事件；審核證據與最終判定記錄 provider／model。
            </div>
          </Panel>

          <Panel title="用量與成本摘要" subtitle="成本圖表列 P1；此處為 mock 摘要。">
            <div className="usage-summary">
              <div className="usage-row">
                <span className="usage-label">本地 Ollama（qwen3.8:27b／qwen4:35b-a3b／qwen3-vl:8b）</span>
                <Progress value={0} tone="ok" />
                <span className="mono">$0.00（本地）</span>
              </div>
              <div className="usage-row">
                <span className="usage-label">DashScope Qwen3.8-Omni-Flash（短片預審）</span>
                <Progress value={38} tone="info" />
                <span className="mono">$1.06</span>
              </div>
              <div className="usage-row">
                <span className="usage-label">本地 ACE-Step 1.5／Qwen3-TTS</span>
                <Progress value={0} tone="ok" />
                <span className="mono">$0.00（本地）</span>
              </div>
              <div className="usage-row">
                <span className="usage-label">預扣中（未結算）</span>
                <Progress value={8} tone="warn" />
                <span className="mono">${PREAUTH_USD.toFixed(2)}</span>
              </div>
              <div className="usage-row usage-total">
                <span className="usage-label">單日合計（上限 $5.00）</span>
                <Progress value={dailyPct} tone="warn" />
                <span className="mono">${DAILY_USED_USD.toFixed(2)}</span>
              </div>
            </div>
            <ActionRow>
              <button type="button" className="btn btn-sm" onClick={() => pushNotice('已重算 provider_call 用量並對帳預扣（mock）')}>
                對帳預扣
              </button>
              <button type="button" className="btn btn-sm" onClick={() => pushNotice('已調整單日成本上限為 $5.00、單集上限 $0.80（mock；需 admin scope，僅 REST／本機）')}>
                調整預算上限
              </button>
            </ActionRow>
          </Panel>
        </>
      )}
    </div>
  );
}
