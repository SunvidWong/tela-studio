import { useState } from 'react';
import {
  ActionRow,
  Badge,
  EmptyState,
  InfoNote,
  PageHeader,
  Panel,
  PriorityBadge,
  Progress,
  StateBadge,
  StatTile,
  Tabs,
} from '../components/ui';
import { ASSETS } from '../lib/mock';
import type { PageProps } from '../lib/nav';
import type { AssetItem } from '../lib/types';
import { NoticeBar, useNotice } from '../lib/useNotice';
import { api } from '../lib/api';
import { LiveAssetsPage } from './live/LiveAssetsPage';

type Filter = 'all' | AssetItem['kind'];

const FILTERS: { id: Filter; label: string }[] = [
  { id: 'all', label: '全部' },
  { id: '角色卡', label: '角色卡' },
  { id: '場景卡', label: '場景卡' },
  { id: 'LoRA', label: 'LoRA' },
  { id: '檢查點', label: '檢查點' },
  { id: '配樂', label: '配樂' },
];

export function AssetsPage(props: PageProps) {
  return api.mode === 'live' ? <LiveAssetsPage {...props} /> : <MockAssetsPage {...props} />;
}

function MockAssetsPage({ onNavigate }: PageProps) {
  const [assets, setAssets] = useState<AssetItem[]>(ASSETS.map((a) => ({ ...a })));
  const [filter, setFilter] = useState<Filter>('all');
  const [notice, pushNotice] = useNotice();

  const visible = filter === 'all' ? assets : assets.filter((a) => a.kind === filter);

  const bake = (a: AssetItem) => {
    setAssets((list) => list.map((x) => (x.id === a.id ? { ...x, state: 'ready', meta: `${x.meta.replace('baking 72%', 'baking 100%')} · quantize --lora 完成` } : x)));
    pushNotice(`已呼叫 tela quantize --lora：${a.name} → 烘焙成專用檢查點（mock；舊檢查點保留）`);
  };

  return (
    <div className="page">
      <PageHeader
        index={11}
        title="資產庫"
        priorities={['P0-MVP']}
        subtitle="角色卡、場景卡、LoRA／訓練 Skill、tela 檢查點（INT4／INT8／FL2VA）、配樂與字型；磁碟空間守衛與保留策略。"
        actions={
          <>
            <button type="button" className="btn" onClick={() => pushNotice('已開啟上傳對話框（mock：圖片／音檔／LoRA 權重；寫入 D:\\TelaStudio\\library）')}>
              ⬆ 上傳資產
            </button>
            <button type="button" className="btn" onClick={() => pushNotice('磁碟空間檢查：D: 剩餘 1.86 TB、E: 14.5 TB、B: 11.2 TB；C: 不使用（mock）')}>
              檢查磁碟空間
            </button>
            <button type="button" className="btn" onClick={() => onNavigate('training')}>
              訓練 Skill 工坊 →
            </button>
          </>
        }
      />
      <NoticeBar notice={notice} />
      <InfoNote tone="info">
        mock 模式：此頁保留 mock.ts 展示（不發網路請求）；live 模式改為真實來源：episode artifacts、/library/music、/training/skills、/voices；角色卡／場景卡／檢查點仍為 mock／後端待接（見 LiveAssetsPage）。
      </InfoNote>

      <div className="stat-grid stat-grid-5">
        <StatTile label="角色卡" value={`${assets.filter((a) => a.kind === '角色卡').length} 張`} hint="Ollie／Pinch／Stella；外觀描述＋參考圖＋聲音卡連結" tone="info" icon="☺" />
        <StatTile label="場景卡" value={`${assets.filter((a) => a.kind === '場景卡').length} 張`} hint="海邊花園、動物園入口" tone="info" icon="▣" />
        <StatTile label="LoRA／Skill" value={`${assets.filter((a) => a.kind === 'LoRA').length} 個`} hint="3dsrx v2（branch）；skill-ollie-style v0.3.0 候選" tone="p0launch" icon="✦" />
        <StatTile label="檢查點" value={`${assets.filter((a) => a.kind === '檢查點').length} 個`} hint="h3-int4-fast8／baked-v2（烘焙中）／qwen-image-2.1-int4" tone="p0mvp" icon="❖" />
        <StatTile label="磁碟 D:" value="剩 1.86 TB" hint="models 1.02 TB · projects 318 GB · cache 226 GB" tone="ok" icon="◈" />
      </div>

      <Tabs
        items={FILTERS.map((f) => ({
          id: f.id,
          label: f.label,
          count: f.id === 'all' ? assets.length : assets.filter((a) => a.kind === f.id).length,
        }))}
        active={filter}
        onChange={(id) => setFilter(id as Filter)}
      />

      {visible.length === 0 ? (
        <EmptyState icon="◇" title="這個分類沒有資產" description="切換其他分類，或上傳新資產。" />
      ) : (
        <div className="asset-grid">
          {visible.map((a) => (
            <div className="asset-card" key={a.id}>
              <div className="asset-swatch" style={{ background: `linear-gradient(135deg, ${a.swatch}, color-mix(in srgb, ${a.swatch} 55%, #111))` }}>
                <span className="asset-kind">{a.kind}</span>
                <PriorityBadge p={a.priority} />
              </div>
              <div className="asset-body">
                <div className="asset-head">
                  <div className="asset-name">{a.name}</div>
                  <StateBadge state={a.state} />
                </div>
                <div className="asset-desc">{a.description}</div>
                <div className="asset-meta mono">{a.meta}</div>
                <div className="inline-tags">
                  {a.tags.map((t) => (
                    <Badge key={t} tone="neutral">
                      #{t}
                    </Badge>
                  ))}
                </div>
                <div className="asset-foot">
                  <span className="cell-sub">更新於 {a.updatedAt}</span>
                  <div className="inline-btns">
                    {a.kind === 'LoRA' && a.state === 'baking' && (
                      <button type="button" className="btn btn-sm btn-primary" onClick={() => bake(a)}>
                        完成烘焙
                      </button>
                    )}
                    {a.kind === 'LoRA' && a.state !== 'baking' && (
                      <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已排入 tela quantize --lora 烘焙：${a.name}（mock；exclusive GPU lease）`)}>
                        烘焙 LoRA
                      </button>
                    )}
                    {a.kind === '檢查點' && (
                      <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已設為預設檢查點：${a.name}（mock；升版先跑回歸，版本鎖定 0.5.20 / abi v5）`)}>
                        設為預設
                      </button>
                    )}
                    {a.kind === '配樂' && (
                      <button type="button" className="btn btn-sm" onClick={() => pushNotice(`試聽配樂：${a.name}（mock；-16 LUFS／ducking 由時間線套用）`)}>
                        ▶ 試聽
                      </button>
                    )}
                    {(a.kind === '角色卡' || a.kind === '場景卡') && (
                      <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已開啟 ${a.name} 編輯（mock；外觀描述與參考圖會影響 Q2 審核清單）`)}>
                        編輯
                      </button>
                    )}
                    <button type="button" className="btn btn-sm" onClick={() => pushNotice(`已複製 ${a.id} 的 asset 引用（mock）`)}>
                      引用
                    </button>
                  </div>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="grid-2">
        <Panel title="角色卡 × Q2 審核清單對照" subtitle="Q2 審核清單沿用 Ollie QA checklist，可依系列設定。">
          <ul className="plain-list">
            <li><strong>Ollie</strong>：黃色小鴨、頭頂一撮毛、青綠色圍巾——Q2 逐項核對「角色外觀符合角色卡」。</li>
            <li><strong>Pinch</strong>：藍白條紋螺殼；動作快、愛指東西。</li>
            <li><strong>Stella</strong>：五角橘色海星；溫柔、說話慢。</li>
            <li>可接受的小問題：遠景細節差異、少量睫毛；不可接受：多出角色複製、缺角色、臉部融化、多肢、風格突變、畫面文字／縫線。</li>
          </ul>
          <ActionRow>
            <button type="button" className="btn btn-sm" onClick={() => pushNotice('角色 embedding 相似度檢查列 P1（需先建立 embedding 索引；mock）')}>
              角色 embedding 相似度（P1）
            </button>
            <button type="button" className="btn btn-sm" onClick={() => onNavigate('script')}>
              查看分鏡 → 
            </button>
          </ActionRow>
        </Panel>

        <Panel title="磁碟空間與保留策略" subtitle="根目錄 D:\TelaStudio（不使用 C:）；素材不自動刪除，備份到 D:。">
          <div className="disk-row">
            <div className="disk-head">
              <span className="cell-strong">D: 專案盤</span>
              <span className="mono">剩 1.86 TB / 2.0 TB</span>
            </div>
            <Progress value={74} tone="warn" label="已使用 74%" />
            <div className="cell-sub">models 1.02 TB · projects 318 GB · cache 226 GB · library 96 GB · tools 8.4 GB · studio.db 412 MB</div>
          </div>
          <div className="disk-row">
            <div className="disk-head">
              <span className="cell-strong">R: 資源盤（可選歸檔）</span>
              <span className="mono">剩 14.5 TB</span>
            </div>
            <Progress value={8} tone="ok" label="已使用 8%" />
          </div>
          <div className="disk-row">
            <div className="disk-head">
              <span className="cell-strong">B: 備份盤</span>
              <span className="mono">剩 11.2 TB</span>
            </div>
            <Progress value={4} tone="ok" label="已使用 4%" />
          </div>
          <div className="disk-row">
            <div className="disk-head">
              <span className="cell-strong">C: 系統盤</span>
              <Badge tone="danger">禁止寫入（守衛啟用中）</Badge>
            </div>
            <div className="cell-sub">只保留 OS 與既有系統；OS pagefile／崩潰傾印不在管轄。</div>
          </div>
          <InfoNote tone="info">
            舊版永不覆蓋：每次生成都是新版本；checkpoint／runs 只保留 promoted 與必要回溯版本，其餘依保留策略清理或移到 D:\TelaStudioBackup。
          </InfoNote>
        </Panel>
      </div>
    </div>
  );
}
