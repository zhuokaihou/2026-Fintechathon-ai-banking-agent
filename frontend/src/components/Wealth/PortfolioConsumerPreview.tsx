import { readPortfolioPlan, readReviewSnapshot } from '../../services/wealthPortfolioReview';
import { useState } from 'react';
import fixture from '../../../../tests/fixtures/wealth_portfolio_contract_v1/f01.json';
import multiAccountFixture from '../../../../tests/fixtures/wealth_portfolio_contract_v1/f18.json';
import missingValuationFixture from '../../../../tests/fixtures/wealth_portfolio_contract_v1/f10.json';
import AssetSummaryCard from '../AssetSummary';
import summaryCases from '../../../../tests/fixtures/wealth_portfolio_contract_v1/asset_summary_cases.json';
import type {AssetSummary} from '../../services/wealth';
import { money } from '../../services/wealth';
import type { Account } from '../../services/bank';
import Wealth from './index';
import ProductPicker from './ProductPicker';
import { recordedGroups, recordedNextGroup, recordedDetail, recordedComparison, recordedF11Plan, recordedF11Snapshot, recordedF11Selection, recordedRevision, recordedPrepare } from './FixtureProductProvider';
import { emptyProductSelection, selectionForScope } from './productSelection';
import type { ProductSelectionState } from './productSelection';
import AllocationReview from './AllocationReview';
import TableWorkbench from './TableWorkbench';
import LiveTablePanel from './LiveTablePanel';
import StructuredActionPanel from './StructuredActionPanel';
import HandoffReviewPreview from './HandoffReviewPreview';
import {recordedTableAssets,recordedTableDetail} from './FixtureTableProvider';
import {recordedReturns,returnsScenarios,returnsPreviewNotice,returnsScenarioNotice} from './FixtureReturnsProvider';
import type {ReturnsPreviewSource} from './ReturnsView';
import './consumerPreview.css';

const bucketLabels: Record<string, string> = { cash_management: '活钱', stable: '稳健', growth: '进取' };
const stages = ['读取资产与评估', '查看配置与候选', '选择产品与比例', '核对差额与预览', '本人确认与验证', '持仓与收益'];
const percent = (ratio: string) => (Number(ratio) * 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 });

const returnsPreview:ReturnsPreviewSource={load:async(query,scenario)=>recordedReturns(query,scenario),scenarios:returnsScenarios,notice:returnsPreviewNotice,scenarioNotice:returnsScenarioNotice,defaultDate:'2026-10-09'};

interface Props { onReturn?:()=>void; accounts: Account[]; revision: number; onActivity: () => void; userId: string }

/** B0样例消费与银行联调入口；样例本身不能生成银行命令。 */
export default function PortfolioConsumerPreview(props: Props) {
  const [scenario, setScenario] = useState<'F01' | 'F18' | 'F10' | 'F11'>('F01');
  const [panel, setPanel] = useState<'plan' | 'products' | 'positions' | 'manual' | 'actions'>('plan');
  const [groups, setGroups] = useState(recordedGroups);
  const [productSelection, setProductSelection] = useState(() => emptyProductSelection(fixture.snapshot.asset_scope_id));
  const [reviewing, setReviewing] = useState(false);
  const [reviewEpoch, setReviewEpoch] = useState(0);
  const [tableSource,setTableSource]=useState<'fixture'|'bank'>('fixture');
  const [tableAssets]=useState(recordedTableAssets);
  const tablePanel=panel==='positions';
  const snapshot = scenario === 'F01' ? fixture.snapshot : scenario === 'F11' ? recordedF11Snapshot() : scenario === 'F18' ? multiAccountFixture.snapshot : missingValuationFixture.snapshot;
  const missing = !snapshot.valuation_complete;
  const selection = selectionForScope(productSelection, snapshot.asset_scope_id);
  const changeSelection = (next: ProductSelectionState) => { setProductSelection(next); setReviewing(false); };
  const changeScenario = (next: typeof scenario) => {
    setScenario(next); setReviewing(false); setGroups(recordedGroups());
    const scope = next === 'F01' ? fixture.snapshot.asset_scope_id : next === 'F11' ? recordedF11Snapshot().asset_scope_id : next === 'F18' ? multiAccountFixture.snapshot.asset_scope_id : missingValuationFixture.snapshot.asset_scope_id;
    setProductSelection(emptyProductSelection(scope));
  };
  const loadSeven = () => {setScenario('F11');setGroups(recordedGroups());setProductSelection(recordedF11Selection());setPanel('products');setReviewEpoch(value=>value+1);setReviewing(true);};

  return <section className="consumer-preview" aria-label="理财手动流程开发预览">
    <div className="consumer-fixture-banner"><strong>B5 · 统一操作入口预览</strong><span>{panel === 'manual'||panel==='actions'||tablePanel&&tableSource==='bank' ? '当前账户' : '演示数据'}</span>{props.onReturn?<button className="secondary" onClick={props.onReturn}>返回原有银行工作台（保留输入）</button>:<a href="/">返回原有银行工作台</a>}</div>
    <header className="consumer-heading"><p className="eyebrow">理财 · 手动操作流程</p><h1>先看清资产，再决定怎么安排。</h1><p>资产、当前方案和操作入口保持可见。每一步完成后，再明确进入下一步。</p></header>
    <div className="consumer-columns">
      <main>
        {panel !== 'manual' && panel!=='actions' && !tablePanel && <AssetSummaryCard variant="fixture" label={`示例总资产 · ${scenario}`} data={summaryCases[scenario] as AssetSummary}/>}
        <section className="consumer-card" aria-label="操作入口"><h2>你想先做什么？</h2><div className="consumer-entry-grid">
          <button aria-pressed={panel === 'plan'} onClick={() => setPanel('plan')}><strong>理财规划</strong><span>查看整体配置样例</span></button>
          <button aria-pressed={panel === 'products'} onClick={() => setPanel('products')}><strong>产品推荐</strong><span>候选多选、A/C 切换和比较</span></button>
          <button aria-pressed={panel === 'positions'} onClick={() => setPanel('positions')}><strong>查看持仓</strong><span>份额、赎回与实际收益</span></button>
          <button aria-pressed={panel === 'manual'} onClick={() => setPanel('manual')}><strong>手选模拟产品</strong><span>现有产品 → 预览 → 本人确认与验证</span></button>
          <button aria-pressed={panel==='actions'} onClick={()=>setPanel('actions')}><strong>统一手动操作</strong><span>快捷推荐、参数查询与赎回输入</span></button>
        </div></section>
        <section className="consumer-card" hidden={panel==='actions'} aria-live="polite" aria-label="当前操作内容">
          {panel === 'manual' ? <Wealth {...props} developmentManual /> : panel === 'plan' && scenario !== 'F01' && scenario !== 'F11' ? <><h2>当前资产场景</h2><p>{missing ? '持仓估值缺失，不能生成完整的整体配置或准备交易。' : '该场景用于核对多账户、冻结资金和应收的汇总方式。'}</p><p className="consumer-note">当前未提供绑定此快照的配置方案，不套用其他快照的比例。</p><button className="secondary" onClick={() => changeScenario('F01')}>查看 F01 整体配置样例</button></> : panel === 'plan' ? <><div className="consumer-card-head"><h2>整体配置示例</h2><span>{scenario} · 非投资建议</span></div><p>目标占比的分母是全部示例资产 ¥10,000，不是本次新增投入金额。</p>
            {fixture.plan.buckets.map(bucket => <div className="consumer-bucket" key={bucket.bucket}><div><strong>{bucketLabels[bucket.bucket]}</strong><span>{percent(bucket.target_ratio)}% · {money(bucket.target_fen)}</span></div><div className="consumer-track"><span className={bucket.bucket} style={{ width: `${percent(bucket.target_ratio)}%` }} /></div><small>示例允许区间 {percent(bucket.min_ratio)}%—{percent(bucket.max_ratio)}%</small></div>)}
            <p className="consumer-note">扣除活钱后，进取占其余部分的 62.5%。</p>
            <button onClick={() => setPanel('products')}>选择产品</button><button className="secondary" onClick={loadSeven}>体验七产品整体核对</button><p className="consumer-note">配置图／滑块由 A 提供；当前可体验候选选择、最终比例编辑和差额核对。</p>
          </> : panel === 'products' ? <><p className="consumer-note">虚构候选与行情样例。七产品样例可直接核对；也可将青禾债券调为15%、清岚债券调为5%，其余不变，体验比例修订。其他比例等待配置服务接入。</p><button className="secondary" onClick={loadSeven}>加载 F11 七产品核对样例</button><ProductPicker groups={groups} scopeKey={snapshot.asset_scope_id} selection={selection} onSelectionChange={changeSelection}
            onRefreshGroup={(group, ids) => { const next = recordedNextGroup(group, ids); setGroups(current => current.map(item => item.bucket === group.bucket ? next : item)); }}
            onContinue={() => setReviewing(true)} loadDetail={recordedDetail} loadComparison={recordedComparison} />
          </> : <><h2>持仓与收益查询</h2><div className="table-source-controls"><button className="secondary" aria-pressed={tableSource==='fixture'} onClick={()=>setTableSource('fixture')}>查看 F23 双表样例</button><button className="secondary" aria-pressed={tableSource==='bank'} onClick={()=>setTableSource('bank')}>查询登录账户模拟银行</button></div><p>{tableSource==='fixture'?'F23：12笔虚构订单、9行聚合持仓，用于分页、多选、详情和操作入口核对；不会调用银行交易。':'以下为当前账户的持仓与交易记录。'}</p></>}
        </section>
        <section className="consumer-card" hidden={panel!=='actions'}><StructuredActionPanel key={props.userId} {...props}/><HandoffReviewPreview/></section>
        <section className="consumer-card" hidden={!tablePanel}>
          <div hidden={tableSource!=='fixture'}><TableWorkbench assets={tableAssets} scopeKey={`fixture-f23:${snapshot.asset_scope_id}`} onActivity={()=>{}} loadDetail={recordedTableDetail} fixtureOnly returnsPreview={returnsPreview}/></div>
          {tableSource==='bank'&&<LiveTablePanel userId={props.userId} revision={props.revision} onActivity={props.onActivity} active={tablePanel}/>}
        </section>
        {reviewing && <section className="consumer-card" hidden={panel!=='products'}><AllocationReview key={`${snapshot.asset_scope_id}:${reviewEpoch}:${selection.items.map(i=>i.share.product_id).join(',')}`} plan={scenario==='F11'?recordedF11Plan():readPortfolioPlan(fixture.plan,fixture.plan.context_id)} snapshot={readReviewSnapshot(snapshot,scenario==='F11'?recordedF11Plan():readPortfolioPlan(fixture.plan,fixture.plan.context_id))} selection={selection} onRevise={recordedRevision} onPrepare={recordedPrepare} fixtureOnly /></section>}
      </main>
      <aside className="consumer-sidebar"><section className="consumer-card"><h2>当前步骤</h2><ol className="consumer-steps">{stages.map((label, i) => <li key={label}><span>{i + 1}</span><div><strong>{label}</strong><small>{i === 0 ? 'B0：只读样例已可展示' : i === 1 ? 'B1：候选与份额选择已接入' : i === 2 ? `已选 ${selection.items.length} 个家族；B2 可编辑比例` : i===3 ? 'B2：差额与执行适配已接入' : i===4 ? '七笔授权已通过隔离银行测试；样例不下单' : 'B5：统一动作接口已接入；完整操作链路待验收'}</small></div></li>)}</ol></section>
        <section className="consumer-card"><h2>资料与操作说明</h2><p>办理前请完成风险评估，交易需确认并验证。</p>{panel === 'manual' ? <p className="consumer-note">可按名称或类别选择产品。</p> : <><label htmlFor="consumer-scenario">检查不同资产场景</label><select id="consumer-scenario" value={scenario} onChange={event => changeScenario(event.target.value as typeof scenario)}><option value="F01">F01 · 空持仓整体配置</option><option value="F11">F11 · 七产品整体目标</option><option value="F18">F18 · 两账户、冻结与应收</option><option value="F10">F10 · 持仓估值缺失</option></select><p className="consumer-note">切换资产范围后，请重新选择产品。</p></>}</section>
      </aside>
    </div>
  </section>;
}
