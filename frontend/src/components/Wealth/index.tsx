import {focusWorkspaceTarget} from '../../utils/workspaceFocus';
import { useManualPrefill, type ManualPrefill } from '../../services/manualPrefill';
import RecoveredPlan from './RecoveredPlan';
import ExplanationPopover from '../ExplanationPopover';
import AssetSummaryCard from '../AssetSummary';
import type {useAssetSummary} from '../AssetSummary/useAssetSummary';
import Modal from '../Modal';
import {getNovaWealthCards,isWealthReadCommand,type NovaWealthView,type NovaWealthCommand} from '../../services/nova';
import {wealthFeedback} from '../../utils/wealthFeedback';
import {useEffect,useRef,useState} from 'react';
import * as w from '../../services/wealth';
import type {Account} from '../../services/bank';
import StructuredActionPanel from './StructuredActionPanel';
import './styles.css';
import './wealthPage.css';
import {competitionEnvironment,type WealthContexts} from '../../utils/wealthEnvironment';
interface Props {assetSummary?:ReturnType<typeof useAssetSummary>;accounts:Account[];revision:number;onActivity:()=>void;userId:string;developmentManual?:boolean;agentVisible?:boolean;agentCommand?:NovaWealthCommand;agentContext?:string;agentTaskId?:string;agentRequestId?:string;agentSelection?:NovaWealthView['selected_products'];onSwitchWorkflow?:(target:'planning'|'recommend')=>void;agentCard?:import('../../services/nova').NovaWealthCard;onCardChange?:(changes:Record<string,unknown>)=>Promise<string|undefined>;agentReassess?:boolean;agentRiskAnswers?:Record<string,number>;onView?:(view:Partial<NovaWealthView>)=>void;onPrepared?:(id:string)=>Promise<void>}
type Contexts=WealthContexts;
const explain=(e:unknown)=>(e as {response?:{data?:{detail?:{message?:string}}}})?.response?.data?.detail?.message||(e instanceof Error?e.message:'读取未完成，请刷新后重试。');
/** Formal manual wealth entry. No research tool shell or separate chat workspace. */
export default function Wealth({assetSummary,revision,onActivity,userId,agentVisible,agentCommand,agentContext,agentTaskId,agentRequestId,agentSelection,onSwitchWorkflow,agentCard,onCardChange,agentReassess,agentRiskAnswers,onView,onPrepared}:Props){
 const readOnly = !!agentCommand && isWealthReadCommand(agentCommand.kind);
 const [assessment,setAssessment]=useState<w.Assessment|null>(null),[questionnaire,setQuestionnaire]=useState<w.Questionnaire|null>(null);
 const [contexts,setContexts]=useState<Contexts|null>(null),[answers,setAnswers]=useState<Record<string,number>>(agentRiskAnswers??{});
 useEffect(()=>{if(agentRiskAnswers)setAnswers(agentRiskAnswers);},[agentRequestId,agentRiskAnswers]);
 const [adult,setAdult]=useState(false),[busy,setBusy]=useState(false),[notice,setNotice]=useState(''),[localRevision,setLocalRevision]=useState(0);
 const [manualHandoff, setManualHandoff] = useState<ManualPrefill>();
 const handoffRequest = useRef(0);
 useEffect(()=>()=>{handoffRequest.current++;},[]);
 const [manualRiskOpen, setManualRiskOpen] = useState(false);
 const [manualQuestionnaireOpen, setManualQuestionnaireOpen] = useState(false);
 const assessmentConfirmation = useRef<HTMLButtonElement>(null);
 const [recoveredPlan, setRecoveredPlan] = useState<string>();
 const [reassess,setReassess]=useState(!!agentReassess);
 useEffect(()=>{if(agentCommand?.kind==='assessment')setReassess(!!agentReassess);},[agentCommand?.kind,agentRequestId,agentReassess]);
 useEffect(()=>{let live=true;setNotice('');void Promise.all([
   readOnly ? null : w.get<w.Assessment|null>('/assessments/current'),
   readOnly ? null : w.get<w.Questionnaire>('/questionnaire'),
   w.get<Contexts>('/contexts'),
 ]).then(async([a,q,c])=>{
  if(!live)return;
  const available=competitionEnvironment(c);
  if(available.selected!==c.selected){
    const selected=await w.post<{context_id:string;version:number}>('/contexts/select',{context_id:available.selected,version:c.version});
    available.version=selected.version;
    if(live)onActivity();
  }
  if(live){setAssessment(a);setQuestionnaire(q);setContexts(available);}
 }).catch(e=>{if(live)setNotice(explain(e));});return()=>{live=false;};},[userId,revision,localRevision,agentRequestId,readOnly]);
 useManualPrefill(['wealth'], (handoff) => {
  const request = ++handoffRequest.current;
  const apply = async () => {
    let task = handoff.task;
    if (handoff.sessionId && typeof task.task_id === 'string') {
      const latest = await getNovaWealthCards(handoff.sessionId).catch(()=>null);
      const snapshot = latest?.find(card=>card.task_id===task.task_id);
      if(snapshot) task={...snapshot};
    }
    if(request!==handoffRequest.current)return;
    if (task.context_id && task.context_id !== contexts?.selected) {
      setNotice('理财账户范围已变化，请核对账户后重试。');
      return;
    }
    setManualHandoff({...handoff,task});
    setRecoveredPlan(typeof task.execution_plan_id === 'string' ? task.execution_plan_id : undefined);
    const command = task.command as NovaWealthCommand | undefined;
    if (command?.kind === 'assessment') {
      const view = task.view_context as NovaWealthView | undefined;
      setAnswers(view?.risk_answers ?? {});
      setAdult(view?.risk_adult ?? false);
      setManualRiskOpen(true);
      setManualQuestionnaireOpen(true);
    }
  };
  void apply();
 }, !agentCommand && !!contexts);

 useEffect(() => {
  if (!recoveredPlan || manualRiskOpen) return;
  const target = document.getElementById('wealth-original-plan');
  focusWorkspaceTarget(target);
 }, [manualRiskOpen, recoveredPlan]);

 const act=async(fn:()=>Promise<void>)=>{if(busy)return;setBusy(true);setNotice('');try{await fn();setLocalRevision(n=>n+1);}catch(e){setNotice(explain(e));}finally{setBusy(false);}};
 const assessmentReady=!!assessment?.confirmed&&Date.parse(assessment.expires_at)>Date.now();
 const riskChoice=agentCommand?.kind==='assessment'&&assessmentReady&&!reassess;
 const awaitingRiskConfirmation=!!assessment&&!assessment.confirmed&&Date.parse(assessment.expires_at)>Date.now();
 useEffect(()=>{
   if (manualRiskOpen && !manualQuestionnaireOpen && awaitingRiskConfirmation) assessmentConfirmation.current?.focus();
 },[manualRiskOpen,manualQuestionnaireOpen,awaitingRiskConfirmation]);
 useEffect(()=>{const refresh=()=>{if(document.visibilityState==='visible')setLocalRevision(n=>n+1);};window.addEventListener('focus',refresh);document.addEventListener('visibilitychange',refresh);return()=>{window.removeEventListener('focus',refresh);document.removeEventListener('visibilitychange',refresh);};},[]);
 const changed=()=>{setLocalRevision(n=>n+1);onActivity();};
 const riskStatus=assessment
   ? `风险承受能力 R${assessment.capacity_level} · ${assessmentReady?'已确认':assessment.confirmed?'已过期':'待确认'}`
   : '尚未评估';
 const limits=[
   questionnaire?.daily_limit != null ? `单日最多 ${questionnaire.daily_limit} 次` : '',
   questionnaire?.rolling_year_limit != null ? `滚动 12 个月最多 ${questionnaire.rolling_year_limit} 次` : '',
 ].filter(Boolean);
 const questionnaireForm = questionnaire && <form className="wealth-risk-form" onSubmit={event=>{
   event.preventDefault();
   void act(async()=>{
     const result=await w.post<w.Assessment>('/assessments',{
       questionnaire_version:questionnaire.version, profile_version:questionnaire.profile_version,
       adult, full_capacity:adult, answers,
     });
     setAssessment(result);
     setManualQuestionnaireOpen(false);
   });
 }}>
   <p className="hint">{['请本人作答', ...limits].join(' · ')}</p>
   <div className="wealth-risk-questions">
     {questionnaire.questions.map(q=><label key={q.id}>{q.title}
       <select aria-label={q.title} value={answers[q.id]??''} disabled={busy} onChange={event=>{
         const next={...answers,[q.id]:Number(event.target.value)};
         setAnswers(next);
         onView?.({risk_answers:next});
       }}>
         <option value="" disabled>请选择</option>
         {q.options.map((option,index)=><option key={option} value={index}>{option}</option>)}
       </select>
     </label>)}
   </div>
   <label className="wealth-risk-consent">
     <input type="checkbox" checked={adult} disabled={busy} onChange={event=>{
       const checked=event.target.checked;
       setAdult(checked);
       onView?.({risk_adult:checked});
     }}/>
     <span>我已成年并具有完全民事行为能力，以上由本人作答。</span>
   </label>
   <div><button disabled={busy||!adult||questionnaire.questions.length===0||!questionnaire.questions.every(q=>answers[q.id]!=null)}>提交本人答案</button></div>
 </form>;
 const reviewResult=assessment && awaitingRiskConfirmation &&
   <div className="wealth-risk-result">
     <p>{assessment.purchase_allowed?'请核对上方评估结果。':'当前评估结果不允许申购。'}</p>
     <button type="button" ref={assessmentConfirmation} disabled={busy} onClick={()=>void act(async()=>{
       await w.post(`/assessments/${assessment.assessment_id}/confirm`,{});
       setAssessment(current=>current?.assessment_id===assessment.assessment_id ? {...current,confirmed:true} : current);
       setReassess(false);
       changed();
     })}>确认评估结果</button>
   </div>;
 const riskEntry=<div className="wealth-risk-entry">
      <button type="button" className="secondary" aria-haspopup="dialog" onClick={()=>{
        setManualQuestionnaireOpen(current=>current||(!assessment||Date.parse(assessment.expires_at)<=Date.now()));
        setManualRiskOpen(true);
      }}>本人风险评估</button>
      <span>{riskStatus}</span>
    </div>;
 const riskRules=<ExplanationPopover label="产品风险与交易规则">
      <ul>
        <li>投资可能损失本金。</li>
        <li>交易按最新有效净值办理，受产品持有期、开放时间和额度限制。</li>
        <li>模拟申购和赎回成交后即时入账，成交后不可撤回。</li>
      </ul>
    </ExplanationPopover>;
 return <section className="wealth-page">
  {!agentCommand && (assetSummary ? <AssetSummaryCard {...assetSummary} onRefresh={assetSummary.refresh} variant="compact" actions={riskEntry}/> : riskEntry)}
  {notice&&!(manualRiskOpen&&!agentCommand)&&<p role="alert">{wealthFeedback(notice)}</p>}
  {riskChoice&&<section aria-label="风险评估选择"><p>当前已确认的风险评估等级：R{assessment?.capacity_level}</p><button onClick={()=>setReassess(true)}>重新评估风险</button><button className="secondary" onClick={()=>setNotice('已保留当前有效的风险评估结果。')}>保持当前评估</button></section>}
  {agentCommand && !readOnly && !riskChoice && (!assessmentReady || agentCommand.kind==='assessment') &&
    <section className="wealth-risk-inline" aria-label="本人风险评估">
      <h3>本人风险评估</h3>
      <p>{riskStatus}</p>
      {questionnaire && <details open={!assessmentReady || reassess}>
        <summary>填写／重新评估</summary>
        {questionnaireForm}
      </details>}
      {reviewResult}
    </section>}
  {!agentCommand && manualRiskOpen && <Modal className="wealth-risk-backdrop"
    onDismiss={()=>setManualRiskOpen(false)} dismissLabel="关闭风险评估">
    <section className="wealth-risk-dialog wealth-page" role="dialog" aria-modal="true" aria-labelledby="wealth-risk-title">
      <div className="wealth-risk-dialog-heading"><div>
        <h2 id="wealth-risk-title">本人风险评估</h2><p>{riskStatus}</p>
      </div></div>
      {notice&&<p role="alert">{wealthFeedback(notice)}</p>}
      {!questionnaire&&!notice&&<p role="status">正在读取问卷…</p>}
      {!questionnaire&&notice&&<div><button type="button" className="secondary" onClick={()=>setLocalRevision(value=>value+1)}>重新读取问卷</button></div>}
      {assessment&&!manualQuestionnaireOpen&&reviewResult}
      {manualQuestionnaireOpen ? questionnaireForm : questionnaire&&
        <div><button type="button" className="secondary" onClick={()=>setManualQuestionnaireOpen(true)}>重新评估</button></div>}
    </section>
  </Modal>}
  {recoveredPlan && <section className="card wealth-original-plan" id="wealth-original-plan" tabIndex={-1}>
   <div className="wealth-recovery-tools">{riskRules}</div>
   <RecoveredPlan key={recoveredPlan} id={recoveredPlan} onPrepared={async id => { setRecoveredPlan(id); }} onActivity={changed} />
   <button type="button" className="secondary" onClick={() => { setRecoveredPlan(undefined); setManualHandoff(undefined); }}>返回理财工作台</button>
  </section>}
  {!recoveredPlan&&contexts&&(!agentCommand||readOnly||assessmentReady)&&<StructuredActionPanel agentVisible={agentVisible} workspaceActions={!agentCommand?riskRules:undefined} manualHandoff={manualHandoff} agentCommand={agentCommand} agentContext={agentContext} agentTaskId={agentTaskId} agentRequestId={agentRequestId} agentSelection={agentSelection} onSwitchWorkflow={onSwitchWorkflow} agentCard={agentCard} onCardChange={onCardChange} onView={onView} onPrepared={onPrepared} key={`${userId}:${contexts.selected}`} userId={userId} revision={revision+localRevision} onActivity={changed}/>}
 </section>;
}
