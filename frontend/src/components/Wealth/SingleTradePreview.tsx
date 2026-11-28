import Modal from '../Modal';
import {useTaskCompletion} from '../NovaTaskPresentation';
import {useState} from 'react';
import * as w from '../../services/wealth';
import type {SecondFactor as Factor} from '../../services/bank';
import {SecondFactor} from '../SecondFactor';
import VerificationDialog from '../SecondFactor/VerificationDialog';
import TradeConfirmation from './TradeConfirmation';
import {statusLabels} from './tradeStatus';
import {wealthRequestFailure} from '../../utils/wealthFeedback';
import { captureActiveSession } from '../../utils/sessionAuthentication';

/** Bank preview/confirm/verify/execute shared by the three B4 input modes. */
export default function SingleTradePreview({preview:initial,onClose,onActivity,onCompleted,redemption}:{preview:w.Preview;onClose:()=>void;onActivity:()=>void;onCompleted?:(message:string)=>void;redemption?:{holding_ratio:string;estimated_market_value_fen:number}}){
  const finishTask=useTaskCompletion();
  const [preview,setPreview]=useState(initial);const [consent,setConsent]=useState(false);
  const [factor,setFactor]=useState<Factor|null>(null);const [code,setCode]=useState('');
  const [busy,setBusy]=useState(false);const [notice,setNotice]=useState('');const [done,setDone]=useState(false);
  const [showVerification,setShowVerification]=useState(true);
  const act=async(work:(isCurrent:()=>boolean)=>Promise<void>)=>{
    const isCurrent = captureActiveSession();
    if (!isCurrent()) return;
    setBusy(true);setNotice('');
    try{await work(isCurrent);}catch(error){if(isCurrent())setNotice(wealthRequestFailure(error));}finally{setBusy(false);}
  };
  const execute=async(isCurrent:()=>boolean)=>{
    if (!isCurrent()) return;
    const result=await w.post<w.Order>(`/previews/${preview.authorization_id}/execute`,{});
    if (!isCurrent()) return;
    setDone(true);setCode('');const message=`${statusLabels[result.status]??'状态待核对'}；${result.status==='SETTLED'?'模拟即时成交成功，资金与持仓已刷新':'交易结果待核对，请刷新状态'}。`;setNotice(message);onCompleted?.(message);onActivity();if(result.status==='SETTLED'&&finishTask){onClose();finishTask();}
  };
  const direction=preview.command.direction==='purchase'?'申购':'赎回';
  const verifying=!done&&preview.authorization_status==='AWAITING_MFA';
  const verify = () => {
    if (!factor) return;
    return act(async isCurrent => {
      const result=await w.post<{status:string}>(`/previews/${preview.authorization_id}/verify`,{
        proof:code,method:factor.method,challenge_id:factor.method==='sms'?factor.challengeId:undefined,
      });
      if (!isCurrent()) return;
      setPreview({...preview,authorization_status:result.status});setCode('');await execute(isCurrent);
    });
  };
  if (verifying && !finishTask && showVerification) return <VerificationDialog purpose="wealth" referenceId={preview.authorization_id}
    factor={factor} onFactor={setFactor} code={code} onCode={setCode} onSubmit={verify}
    onDismiss={()=>{setCode('');setShowVerification(false);}}
    disabled={busy} error={notice} submitLabel={`验证并提交${direction}`} summary={<p>{preview.product_name} · {direction}</p>} />;
  return <Modal className="wealth-modal" scope={finishTask ? 'wealth wealth-page nova-verification-context' : 'wealth wealth-page'} onDismiss={onClose} dismissDisabled={busy}
    dismissLabel={`关闭${direction}预览`}><section className="card confirmation-review-list" role="dialog" aria-modal="true" aria-label={`${direction}本人确认`}><h3>核对{direction}</h3>
    <TradeConfirmation preview={preview} redemption={redemption}/>
    {!done&&preview.authorization_status==='AWAITING_CONFIRMATION'&&<div className="confirmation-consent"><label><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)} disabled={busy}/>本人已阅读披露并同意本笔{direction}</label><div className="confirmation-actions"><button disabled={busy||!consent} onClick={()=>act(async()=>{const result=await w.post<{status:string}>(`/previews/${preview.authorization_id}/confirm`,{digest:preview.digest,disclosure_version:preview.command.disclosure_version,accepted:true});setPreview({...preview,authorization_status:result.status});})}>本人确认本笔{direction}</button></div></div>}
    {verifying&&(finishTask
      ? <><SecondFactor purpose="wealth" referenceId={preview.authorization_id} factor={factor} onChange={setFactor} onCode={setCode} disabled={busy}/><label>6位验证码<input aria-label={`${direction}验证码`} inputMode="numeric" autoComplete="off" maxLength={6} value={code} onChange={e=>setCode(e.target.value.replace(/\D/g,''))}/></label><button disabled={busy||!factor||code.length!==6} onClick={verify}>验证并提交{direction}</button></>
      : <button disabled={busy} onClick={()=>setShowVerification(true)}>继续身份验证</button>)}
    {!done&&preview.authorization_status==='VALID'&&<button disabled={busy} onClick={()=>act(execute)}>继续提交</button>}
    {notice&&<p role="alert">{notice}</p>}
  </section></Modal>;
}
