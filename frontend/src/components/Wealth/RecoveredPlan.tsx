import { useEffect, useRef, useState } from 'react';
import * as w from '../../services/wealth';
import { wealthRequestFailure } from '../../utils/wealthFeedback';
import PlanExecution from './PlanExecution';

/** Resumes bank references, never replays a chat message as a trade. */
export default function RecoveredPlan({ id, onPrepared, onActivity, onCompleted }: {
  id: string;
  onPrepared?: (id: string) => Promise<void>;
  onActivity: () => void;
  onCompleted?: () => void;
}) {
 const [plan,setPlan]=useState<w.Plan|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 useEffect(()=>{let live=true;void w.get<w.Plan>(`/plans/${id}/progress`).then(p=>{if(live)setPlan(p);}).catch(e=>{if(live)setError(wealthRequestFailure(e));});return()=>{live=false;};},[id]);
 const continued=useRef(false);
 const continuePurchase=async()=>{
  if(!plan||busy||continued.current)return;continued.current=true;setBusy(true);setError('');
  try{
   const result=await w.post<{plan:w.PortfolioPlan;prepared:w.PreparedPortfolio}>(`/plans/${plan.plan_id}/continue-purchase`,{version:plan.version});
   if(result.prepared.execution_plan&&result.prepared.execution_plan_id){await onPrepared?.(result.prepared.execution_plan_id);setPlan(result.prepared.execution_plan);}
   else setError('实际到账已核实，当前不需要继续申购。');
  }catch(e){setError(`${wealthRequestFailure(e)} 已到账资金保留为现金。`);continued.current=false;}
  finally{setBusy(false);onActivity();}
 };
 const needsPurchase=plan?.stage==='SELL'&&!!(plan as w.Plan&{portfolio_plan?:w.PortfolioPlan}).portfolio_plan?.planning;
 return <section><p>继续办理原交易方案</p>{error&&<p role="alert">{error}</p>}{!plan&&!error&&<p role="status">正在读取原交易方案…</p>}
  {plan&&<PlanExecution key={`${plan.plan_id}:${plan.version}`} plan={plan} onActivity={onActivity} onCompleted={()=>{if(needsPurchase)void continuePurchase();else onCompleted?.();}}/>}
  {needsPurchase&&plan?.items.length&&plan.items.every(i=>i.status==='SETTLED')?<button disabled={busy} onClick={()=>void continuePurchase()}>{busy?'正在核实实际到账…':'核实到账后继续申购'}</button>:null}
 </section>;
}

