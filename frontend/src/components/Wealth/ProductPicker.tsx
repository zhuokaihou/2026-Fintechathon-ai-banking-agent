import AgentStepCard,{WealthStepContext,useStepReady} from './AgentStepCard';
import { useEffect, useState,useContext } from 'react';
import type {ReactNode} from 'react';
import type { CandidateGroup } from '../../services/wealth';
import { money } from '../../services/wealth';
import ProductDetail from './ProductDetail';
import type { ProductDetailLoader } from './ProductDetail';
import ProductComparison from './ProductComparison';
import type { ComparisonLoader } from './ProductComparison';
import { displayedShare, groupMessage, performanceText, selectionForScope, toggleProduct } from './productSelection';
import {candidateStage} from './stepFlow';
import type { ProductSelectionState } from './productSelection';
import { oneYearSharpe, type SavedSharpe } from './oneYearSharpe';
import './productPicker.css';

const bucketNames: Record<string, string> = { cash_management: '活钱', stable: '稳健', growth: '进取' };
const feeRate = (rate: string | null) => rate == null ? '未提供' : `${(Number(rate) * 100).toLocaleString('zh-CN', { maximumFractionDigits: 4 })}%`;

interface Props {
  groups: CandidateGroup[]; scopeKey: string; selection: ProductSelectionState;
  onSelectionChange: (selection: ProductSelectionState) => void;
  onRefreshGroup: (group: CandidateGroup, selectedFamilyIds: string[]) => void;
  onContinue?: (selection: ProductSelectionState) => void;
  loadDetail?: ProductDetailLoader; loadComparison?: ComparisonLoader;
  busy?: boolean; error?: string;selectionLocked?:boolean;
  showBuckets?: boolean;selectionDescription?:string;allowEmptySelection?:boolean;
  beforeContinue?:ReactNode;continueDisabled?:boolean;planningRefresh?:boolean;
  requiredBuckets?:string[];
}
export default function ProductPicker({ groups, scopeKey, selection, onSelectionChange, onRefreshGroup, onContinue, loadDetail, loadComparison, busy = false, error,selectionLocked=false, showBuckets = true,selectionDescription,allowEmptySelection=false,beforeContinue,continueDisabled=false,planningRefresh=false,requiredBuckets }: Props) {
  const state = selectionForScope(selection, scopeKey);
  const [detailId, setDetailId] = useState<{id:string;version:number;name?:string} | null>(null);
  const [comparing, setComparing] = useState(false);
  const steps=useContext(WealthStepContext);
  useStepReady('selected',steps?.reopenedStage!=='selected'&&(state.items.length>0||allowEmptySelection));
  useEffect(() => { setDetailId(null); setComparing(false); }, [scopeKey]);
  return <section className="product-picker" aria-label="产品选择">
    <div className="consumer-card-head"><h2>选择适合的产品</h2><span>已选 {state.items.length} 个产品</span></div>
    <p>{selectionDescription??'请选择希望购买的产品，所选产品会保留在下方列表中。'}</p>
    {error && <p role="alert">{error}</p>}{busy && <p role="status">正在读取候选…</p>}
    {groups.map((group, index) => {
      const message = groupMessage(group);
      const cards = group.items.map(candidate => {
        const share = displayedShare(candidate, state);
        const saved = candidate.evidence?.cached_sharpe as Partial<Record<string, SavedSharpe>> | undefined;
        const sharpe = share && candidate.evidence?.fixture_only === false
          ? oneYearSharpe(share.product_id, saved?.[share.product_id]) : undefined;
        return { candidate, share, sharpe };
      }).sort((left, right) => {
        const leftSharpe = left.sharpe ?? Number.NEGATIVE_INFINITY;
        const rightSharpe = right.sharpe ?? Number.NEGATIVE_INFINITY;
        return leftSharpe === rightSharpe ? 0 : rightSharpe - leftSharpe;
      });
      return <AgentStepCard stage={candidateStage(showBuckets,group.bucket)} canContinue={!busy&&!selectionLocked&&(state.items.some(i=>!group.bucket||i.candidate.bucket===group.bucket)||!!group.bucket&&!!requiredBuckets&&!requiredBuckets.includes(group.bucket))} onAdvance={()=>{if(!busy&&!selectionLocked&&group.bucket!=='cash_management')onRefreshGroup(group,state.items.map(item=>item.candidate.family_id));}} title={`${bucketNames[group.bucket||'']||'产品'}候选`} key={`${group.bucket??'general'}-${index}`}><section className="picker-group" key={`${group.bucket ?? 'general'}-${index}`} aria-label={`${bucketNames[group.bucket || ''] || '产品'}候选组`}>
        <div className="consumer-card-head"><h3>{bucketNames[group.bucket || ''] || '产品'}候选</h3>{group.bucket!=='cash_management' && (group.next_cursor || planningRefresh && group.items.length>0) && <button className="secondary" disabled={busy||selectionLocked} onClick={() => onRefreshGroup(group, state.items.map(item => item.candidate.family_id))}>换一批{bucketNames[group.bucket || ''] || '产品'}</button>}</div>
        {message ? <p className="consumer-empty">{message}</p> : !cards.length ? <p>当前没有候选资料。</p> : <div className="picker-cards">{cards.map(({ candidate, share, sharpe }) => {
          const selected = state.items.some(item => item.candidate.family_id === candidate.family_id);
          const performance = share && performanceText(share.performance.one_year);
          return <article key={candidate.family_id} className={`picker-card ${selected ? 'selected' : ''}`}>
            <div className="picker-card-heading">
              <label className="picker-check"><input type="checkbox" checked={selected} disabled={busy || selectionLocked || !share} onChange={() => onSelectionChange(toggleProduct(state, candidate))} /><strong>{candidate.name}</strong></label>
              {share && <button type="button" className="secondary" aria-label={`查看${candidate.name}详情`} disabled={busy||selectionLocked} onClick={() => setDetailId({id:share.product_id,version:share.product_version,name:candidate.name})}>查看详情</button>}
            </div>
            {!share ? <p>当前没有可申购的有效份额，不能选择。</p> : <>
              <div className="picker-share"><span>{share.share_class && `${share.share_class}类 · `}R{share.product_risk_level}</span></div>
              {share.performance.one_year.status==='available'&&performance&&<div className="picker-performance"><strong>{performance.label}：{performance.value}</strong></div>}
              <p className="picker-fees">起购 {money(share.min_amount_fen)} · 申购 {feeRate(share.fees.purchase_fee_rate)} · 销售服务 {feeRate(share.fees.sales_service_fee_rate)}</p>
              {sharpe !== undefined && <p className="picker-fees"><strong>近一年夏普比率 {sharpe.toFixed(2)}</strong></p>}
            </>}
          </article>;
        })}</div>}
      </section></AgentStepCard>;
    })}
    <AgentStepCard stage="selected" canContinue={state.items.length>0||allowEmptySelection} nextFocus={showBuckets?['budget','本次规划资金']:['amounts','填写申购金额']} title="本次已选产品"><section className="picker-selection" aria-label="已选产品"><div className="consumer-card-head"><h3>已选产品 · 换批后保留</h3><button className="secondary" disabled={state.items.length < 2} onClick={() => setComparing(true)}>比较已选产品</button></div>
      {!state.items.length ? <p>尚未选择产品。</p> : <ul>{state.items.map(({ candidate, share }) => <li key={candidate.family_id}><span><strong>{candidate.name}{share.share_class ? ` · ${share.share_class}类` : ''}</strong><small>{showBuckets?`${bucketNames[candidate.bucket]} · `:''}{share.product_id}</small></span><button className="secondary" onClick={()=>setDetailId({id:share.product_id,version:share.product_version,name:candidate.name})}>查看已选产品详情</button><button className="secondary" disabled={busy||selectionLocked} onClick={() => onSelectionChange(toggleProduct(state, candidate))}>移除{candidate.name}</button></li>)}</ul>}
    </section></AgentStepCard>
    {onContinue&&<AgentStepCard stage="budget" title="本次规划资金">{beforeContinue}
      {onContinue && <button disabled={busy || selectionLocked || !allowEmptySelection && !state.items.length || continueDisabled} onClick={() => onContinue(state)}>继续核对所选产品</button>}
    </AgentStepCard>}
    {detailId && <ProductDetail productId={detailId.id} productVersion={detailId.version} productName={detailId.name} onClose={() => setDetailId(null)} loadDetail={loadDetail} />}
    {comparing && <ProductComparison products={state.items.map(item => ({ product_id: item.share.product_id, name: `${item.candidate.name}${item.share.share_class ? ' · '+item.share.share_class+'类' : ''}` }))} onClose={() => setComparing(false)} loadComparison={loadComparison} />}
  </section>;
}
