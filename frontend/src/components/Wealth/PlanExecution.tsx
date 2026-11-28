import AgentStepCard,{useStepReady} from './AgentStepCard';
import CommandReview from './CommandReview';
import { useEffect, useRef, useState } from 'react';
import * as w from '../../services/wealth';
import type { SecondFactor as Factor } from '../../services/bank';
import { SecondFactor } from '../SecondFactor';
import { WorkbenchVerification } from '../SecondFactor/VerificationDialog';
import { useTaskCompletion } from '../NovaTaskPresentation';
import TradeConfirmation from './TradeConfirmation';
import {wealthRequestFailure} from '../../utils/wealthFeedback';
import { captureActiveSession } from '../../utils/sessionAuthentication';

interface Props { plan:w.Plan; initialPreview?:w.PlanPreview|null; onActivity:()=>void; onCompleted?:(message:string)=>void }
/** Existing plan endpoints and shared second factor; no alternative authority. */
export default function PlanExecution({plan:initial,initialPreview=null,onActivity,onCompleted}:Props){
  const inNova = Boolean(useTaskCompletion());
  const [plan,setPlan]=useState(initial);const [preview,setPreview]=useState<w.PlanPreview|null>(initialPreview);
  const [consent,setConsent]=useState(false);const [stage,setStage]=useState<'PREVIEW'|'CONFIRMED'|'VERIFIED'>('PREVIEW');
  const [factor,setFactor]=useState<Factor|null>({method:'totp'});const [code,setCode]=useState('');
 useEffect(()=>{const clear=()=>{setCode('');setConsent(false);};window.addEventListener('nova-clear-verification',clear);return()=>window.removeEventListener('nova-clear-verification',clear);},[]);
  const [busy,setBusy]=useState(false);const [notice,setNotice]=useState('');
  const [reviewFailed,setReviewFailed]=useState(false);
  // 全部成交后“本人确认与验证”这一步才算完成；整体规划先赎回再申购时，赎回成交后仍要继续申购。
  const sellBeforeBuy=plan.stage==='SELL'&&!!(plan as w.Plan&{portfolio_plan?:{planning?:unknown}}).portfolio_plan?.planning;
  const allSettled=plan.items.length>0&&plan.items.every(item=>item.status==='SETTLED');
  useStepReady('trade',allSettled&&!sellBeforeBuy);
  const progressText=plan.status==='PAUSED' ? '方案已暂停，请先核对已提交的交易。'
    : allSettled ? sellBeforeBuy ? '赎回已到账，请核对后续申购。' : '全部交易已成交。' : '';
  const firstReview=useRef<Promise<w.PlanPreview>|null>(null);
  useEffect(()=>{
    if(preview||initialPreview||initial.status!=='AWAITING_CONFIRMATION'||!initial.items.length)return;
    const isCurrent = captureActiveSession();
    if (!isCurrent()) return;
    let active=true;setBusy(true);
    firstReview.current??=w.post<w.PlanPreview>(`/plans/${initial.plan_id}/preview`,{version:initial.version});
    void firstReview.current.then(value=>{if(active&&isCurrent()){setPreview(value);setReviewFailed(false);}}).catch(e=>{if(active&&isCurrent()){setNotice(wealthRequestFailure(e));setReviewFailed(true);}}).finally(()=>{if(active)setBusy(false);});
    return ()=>{active=false;};
  },[initial,initialPreview]);
  const act=async(work:(isCurrent:()=>boolean)=>Promise<void>,refreshAllowed=false)=>{
    const isCurrent = captureActiveSession();
    if (!isCurrent()) return;
    setBusy(true);setNotice('');try{await work(isCurrent);}catch(e){
    if (!isCurrent()) return;
    const code=(e as {response?:{data?:{detail?:{code?:string}}}})?.response?.data?.detail?.code;
    if(refreshAllowed&&plan.stage==='BUY'&&['QUOTE_CHANGED','AUTHORIZATION_EXPIRED','PREVIEW_REQUIRED'].includes(code??'')){
      try{const updated=await w.post<{plan:w.Plan;preview:w.PlanPreview}>(`/plans/${plan.plan_id}/refresh-review`,{version:plan.version});
        if (!isCurrent()) return;
        setPlan(updated.plan);setPreview(updated.preview);setConsent(false);setStage('PREVIEW');setCode('');setFactor({method:'totp'});
        setNotice('交易明细已更新，请重新核对并确认。');
      }catch(reason){if(isCurrent())setNotice(wealthRequestFailure(reason));}
    }else setNotice(wealthRequestFailure(e));
  }finally{setBusy(false);}};
  const execute=async(isCurrent:()=>boolean)=>{
    if (!isCurrent()) return;
    const current=await w.post<w.Plan>(`/plans/${plan.plan_id}/execute`,{version:plan.version});
    if (!isCurrent()) return;
    setPlan(current);setPreview(null);setCode('');onActivity();
    const message=current.items.every(i=>i.status==='SETTLED')?'模拟即时成交成功，资金与持仓已刷新。':current.last_error?wealthRequestFailure({response:{data:{detail:current.last_error}}}):'部分交易结果待核对，请刷新成交结果。';setNotice(message);if(current.items.every(i=>i.status==='SETTLED'))onCompleted?.(message);};
  const refreshProgress=()=>act(async isCurrent=>{
    const current=await w.get<w.Plan>(`/plans/${plan.plan_id}/progress`);
    if (!isCurrent()) return;
    setPlan(current);onActivity();
    const versionChanged=current.version!==plan.version;
    if(versionChanged||current.items.some(item=>item.status!=='AWAITING_CONFIRMATION')){
      setPreview(null);setConsent(false);setCode('');setStage('PREVIEW');
      setReviewFailed(versionChanged&&current.status==='AWAITING_CONFIRMATION'&&
        current.items.length>0&&current.items.every(item=>item.status==='AWAITING_CONFIRMATION'));
    }
    if(current.items.length&&current.items.every(i=>i.status==='SETTLED'))onCompleted?.('全部成交已核实。');
  });
  const refreshButton=<button className="secondary" disabled={busy} onClick={refreshProgress}>刷新成交结果</button>;
  const verify = () => {
    if (!preview || !factor) return;
    return act(async isCurrent => {
      await w.post(`/plans/${preview.plan_id}/verify`, {
        version:preview.version,proof:code,method:factor.method,challenge_id:factor.method==='sms'?factor.challengeId:undefined,
      });
      if (!isCurrent()) return;
      setCode('');setStage('VERIFIED');await execute(isCurrent);
    },true);
  };
  return <AgentStepCard stage="trade" title="本人确认与验证"><section className="plan-execution" aria-label="银行交易方案">
    {!preview&&<h3>银行交易方案</h3>}
    {!preview&&busy&&<p role="status">正在自动核对交易金额、可用资金和产品条件…</p>}
    {!preview&&!busy&&reviewFailed&&plan.status==='AWAITING_CONFIRMATION'&&<button onClick={()=>act(async()=>{
      setPreview(await w.post<w.PlanPreview>(`/plans/${plan.plan_id}/preview`,{version:plan.version}));setReviewFailed(false);
    },true)}>重试核对交易</button>}
    {!preview&&<CommandReview rows={plan.items}/>}
    {progressText&&!notice&&<p role="status">{progressText}</p>}
    {preview&&<section className="confirmation-review-list" aria-label="整份银行预览"><h3>逐笔核对（{preview.items.length}笔）</h3>
      {preview.items.map(item=><TradeConfirmation key={item.authorization_id} preview={item}/>)}
      {stage==='PREVIEW'&&<div className="confirmation-consent"><label><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)} disabled={busy}/>本人已阅读全部交易与披露，理解本金亏损、费用及流动性，确认采用整份方案</label><div className="confirmation-actions"><button disabled={busy||!consent} onClick={()=>act(async()=>{await w.post(`/plans/${preview.plan_id}/confirm`,{version:preview.version,items:preview.items.map(i=>({authorization_id:i.authorization_id,digest:i.digest,disclosure_version:i.command.disclosure_version,accepted:true}))});setStage('CONFIRMED');},true)}>一次确认整份方案</button></div></div>}
      {stage==='CONFIRMED'&&(inNova
        ? <><SecondFactor key={preview.verification_reference_id} purpose="wealth" referenceId={preview.verification_reference_id}
            factor={factor} onChange={setFactor} disabled={busy}/>
            <label>6位验证码<input aria-label="整份方案验证码" inputMode="numeric" autoComplete="off" maxLength={6}
              value={code} onChange={e=>setCode(e.target.value.replace(/\D/g,''))} disabled={busy}/></label>
            <button disabled={busy||!factor||code.length!==6} onClick={verify}>一次验证并提交整份方案</button></>
        : <WorkbenchVerification key={preview.verification_reference_id} purpose="wealth" referenceId={preview.verification_reference_id}
            factor={factor} onFactor={setFactor} code={code} onCode={setCode} onSubmit={verify} disabled={busy}
            summary={<p>理财方案 · 共 {preview.items.length} 笔</p>} submitLabel="验证并提交整份方案" error={notice} />)}
      {stage==='VERIFIED'&&<button disabled={busy} onClick={()=>act(execute)}>继续提交</button>}
    </section>}
    {notice&&(inNova||stage!=='CONFIRMED')&&<p role="alert" className="consumer-warning">{notice}</p>}
    {preview&&stage==='PREVIEW'
      ? <details className="confirmation-details"><summary>查看交易进度</summary><CommandReview rows={plan.items}/>{refreshButton}</details>
      : refreshButton}
  </section></AgentStepCard>;
}
