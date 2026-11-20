import AgentStepCard,{WealthStepContext,useStepReady,useStepVisible,PICKING_STAGES} from './AgentStepCard';
import { useEffect, useRef, useState,useContext } from 'react';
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
  // 规划流程的活钱、稳健、进取三组候选放在同一张卡片里，用顶部按钮切换查看。
  const bucketGroups=showBuckets?groups.filter(group=>!!group.bucket):[];
  const groupSatisfied=(group:CandidateGroup)=>!busy&&!selectionLocked&&(state.items.some(i=>!group.bucket||i.candidate.bucket===group.bucket)||!!group.bucket&&!!requiredBuckets&&!requiredBuckets.includes(group.bucket));
  const renderGroup=(group:CandidateGroup)=>{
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
    return <section className="picker-group" aria-label={`${bucketNames[group.bucket || ''] || '产品'}候选组`}>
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
      </section>;
  };
  const picking=useStepVisible(PICKING_STAGES);
  return <section className="product-picker" aria-label="产品选择">
    {picking&&<><div className="consumer-card-head"><h2>选择适合的产品</h2><span>已选 {state.items.length} 个产品</span></div>
    <p>{selectionDescription??'请选择希望购买的产品，所选产品会保留在下方列表中。'}</p>
    {error && <p role="alert">{error}</p>}{busy && <p role="status">正在读取候选…</p>}</>}
    {bucketGroups.length>1 ? <BucketTabsStep groups={bucketGroups} satisfied={groupSatisfied} countOf={group=>state.items.filter(item=>item.candidate.bucket===group.bucket).length}
        onAdvance={group=>{if(!busy&&!selectionLocked&&group.bucket!=='cash_management')onRefreshGroup(group,state.items.map(item=>item.candidate.family_id));}}
        renderGroup={renderGroup}/>
      : groups.map((group, index) => <AgentStepCard stage={candidateStage(showBuckets,group.bucket)} canContinue={groupSatisfied(group)} onAdvance={()=>{if(!busy&&!selectionLocked&&group.bucket!=='cash_management')onRefreshGroup(group,state.items.map(item=>item.candidate.family_id));}} title={`${bucketNames[group.bucket||'']||'产品'}候选`} key={`${group.bucket??'general'}-${index}`}>{renderGroup(group)}</AgentStepCard>)}
    <AgentStepCard stage="selected" canContinue={state.items.length>0||allowEmptySelection} title="本次已选产品"><section className="picker-selection" aria-label="已选产品"><div className="consumer-card-head"><h3>已选产品 · 换批后保留</h3><button className="secondary" disabled={state.items.length < 2} onClick={() => setComparing(true)}>比较已选产品</button></div>
      {!state.items.length ? <p>尚未选择产品。</p> : <ul>{state.items.map(({ candidate, share }) => <li key={candidate.family_id}><span><strong>{candidate.name}{share.share_class ? ` · ${share.share_class}类` : ''}</strong><small>{showBuckets?`${bucketNames[candidate.bucket]} · `:''}{share.product_id}</small></span><button className="secondary" onClick={()=>setDetailId({id:share.product_id,version:share.product_version,name:candidate.name})}>查看已选产品详情</button><button className="secondary" disabled={busy||selectionLocked} onClick={() => onSelectionChange(toggleProduct(state, candidate))}>移除{candidate.name}</button></li>)}</ul>}
    </section></AgentStepCard>
    {onContinue&&<AgentStepCard stage="budget" title="本次规划资金">{beforeContinue}
      {onContinue && <button disabled={busy || selectionLocked || !allowEmptySelection && !state.items.length || continueDisabled} onClick={() => onContinue(state)}>继续核对所选产品</button>}
    </AgentStepCard>}
    {detailId && <ProductDetail productId={detailId.id} productVersion={detailId.version} productName={detailId.name} onClose={() => setDetailId(null)} loadDetail={loadDetail} />}
    {comparing && <ProductComparison products={state.items.map(item => ({ product_id: item.share.product_id, name: `${item.candidate.name}${item.share.share_class ? ' · '+item.share.share_class+'类' : ''}` }))} onClose={() => setComparing(false)} loadComparison={loadComparison} />}
  </section>;
}


/** 规划候选的活钱、稳健、进取三组：一张步骤卡，顶部按钮切换类别；各组都满足后一次完成三个步骤。 */
function BucketTabsStep({groups,satisfied,countOf,onAdvance,renderGroup}:{groups:CandidateGroup[];
  satisfied:(group:CandidateGroup)=>boolean;countOf:(group:CandidateGroup)=>number;
  onAdvance:(group:CandidateGroup)=>void;renderGroup:(group:CandidateGroup)=>ReactNode}){
  const context=useContext(WealthStepContext);
  const stages=groups.map(group=>group.bucket as string);
  const stageKey=stages.join('|');
  const [tab,setTab]=useState(stages[0]);
  const consumed=useRef<string>();
  const ready=groups.every(satisfied);
  useEffect(()=>{if(!stages.includes(tab))setTab(stages[0]);},[stageKey]);
  useEffect(()=>{
    if(!context)return;
    const releases=stages.map(stage=>context.register(stage));
    return()=>releases.forEach(release=>release());
  },[stageKey,context?.register]);
  // 聊天推进：next_batch 换对应类别的候选；continue 在各组都已选时完成全部类别步骤。
  useEffect(()=>{
    const command=context?.instruction;
    if(!command?.stage||!stages.includes(command.stage)||consumed.current===command.id)return;
    consumed.current=command.id;
    if(command.action==='next_batch'){
      const group=groups.find(item=>item.bucket===command.stage);
      setTab(command.stage);
      if(group)onAdvance(group);
      return;
    }
    if(ready)context?.complete(...stages);
  },[context?.instruction?.id,context?.instruction?.stage,stageKey,ready]);
  const current=groups.find(group=>group.bucket===tab)??groups[0];
  const missing=groups.filter(group=>!satisfied(group)).map(group=>bucketNames[group.bucket||'']||'产品');
  const tabs=<div className="bucket-tabs" role="tablist" aria-label="候选类别">{groups.map(group=>{
    const count=countOf(group);
    return <button key={group.bucket} type="button" role="tab" aria-selected={tab===group.bucket}
      className={`bucket-tab ${tab===group.bucket?'active':''} ${satisfied(group)?'is-ready':''}`}
      onClick={()=>setTab(group.bucket as string)}>{bucketNames[group.bucket||'']||'产品'}{count?` · 已选${count}`:''}</button>;
  })}</div>;
  // 理财工作台页面没有步骤上下文，保持原样同时展示三组。
  if(!context)return <>{groups.map(group=><div key={group.bucket}>{renderGroup(group)}</div>)}</>;
  const done=stages.every(stage=>context.completed.includes(stage));
  const visible=stages.includes(context.shown??context.active??'');
  return <section hidden={!visible} data-wealth-active={!done&&visible?'true':undefined}
    className={`wealth-step-card ${done?'is-completed':''}`} aria-label="候选产品">
    <header><strong>候选产品{done?' · 已完成':''}</strong></header>
    <div className="wealth-step-body">
      {tabs}
      <fieldset disabled={done||!visible}>{renderGroup(current)}</fieldset>
      {!done&&!ready&&<p className="consumer-note">还需要在{missing.join('、')}中各选择一个产品，可以点上方按钮切换类别。</p>}
    </div>
    {!done&&ready&&<button type="button" onClick={()=>context.complete(...stages)}>继续</button>}
  </section>;
}
