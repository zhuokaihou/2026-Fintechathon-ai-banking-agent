import {trackCardSave,useNovaPresentation,useTaskCompletion} from './NovaTaskPresentation';
import Modal from './Modal';
import {WealthStepContext} from './Wealth/AgentStepCard';
import {useEffect,useRef,useState,useCallback} from 'react';
import type {NovaWealthCard as Card} from '../services/nova';
import {updateNovaWealthCard,saveNovaWealthView,flushNovaWealthView,getNovaWealthCards,changeNovaTaskCard,queueNovaWealthWrite} from '../services/nova';
import Wealth from './Wealth';
import RecoveredPlan from './Wealth/RecoveredPlan';
import {wealthRequestFailure} from '../utils/wealthFeedback';
import './Wealth/novaWealth.css';
import {stepOrder,activeStep,shownStep,progressNodes,stepLabels,reconcileCompletedSteps,restoreReviewedSteps} from './Wealth/stepFlow';
import {restoreWealthInputs} from './Wealth/restoreInputs';
import {WealthFormOptionsContext} from './Wealth/formOptions';

const titles:Record<Card['command']['kind'],string>={assets:'理财资产',positions:'我的持仓',returns:'理财收益',detail:'产品详情',compare:'产品比较',assessment:'本人风险评估',recommend:'目标产品推荐',planning:'理财规划',purchase:'申购',redeem:'赎回',resume:'恢复理财任务',abandon:'放弃草稿',clarify:'补充理财需求'};

export default function NovaWealthCard({card,userId,disabled,onUpdated,onActivity,inWorkspace=false,collapsed=false}:{card:Card;userId:string;disabled:boolean;inWorkspace?:boolean;collapsed?:boolean;onUpdated:(cards:Card[])=>void;onActivity:()=>void}){
 const {confirm}=useNovaPresentation();
 const finishTask=useTaskCompletion();
 const readOnly=['assets','positions','returns','detail','compare'].includes(card.command.kind)&&!card.execution_plan_id;
 const [expanded,setExpanded]=useState(true),[revision,setRevision]=useState(0),[error,setError]=useState('');
 // A newly prepared plan stays in the live shared component. Only a remount restores it.
 const [recovered]=useState(card.execution_plan_id);
 const restoredInstruction=useRef(card.instruction?.id);
 const current=useRef(card);
 if(current.current.task_id!==card.task_id||current.current.version<=card.version)current.current=card;
 const root=useRef<HTMLElement|null>(null);
 const saveDraft=useCallback((patch:Partial<NonNullable<Card['view_context']>>)=>{
  const {task_id,request_id,draft_epoch}=current.current;
  if(Array.isArray(patch.completed_stages)){completedRef.current=patch.completed_stages as string[];setCompleted(completedRef.current);}
  void queueNovaWealthWrite(task_id,async()=>{
   const latest=current.current;
   if(latest.task_id!==task_id||latest.request_id!==request_id||latest.draft_epoch!==draft_epoch)return;
   await saveNovaWealthView(latest,patch);
  }).catch(()=>{});
 },[]);
 const [registered,setRegistered]=useState<string[]>([]);
 const registrations=useRef(new Map<string,number>());
 const savedSteps=()=>restoreReviewedSteps(card.view_context?.completed_stages??[],
  !!(card.view_context?.selection_reviewed||card.execution_plan_id||card.form?.portfolio));
 const [completed,setCompleted]=useState<string[]>(savedSteps);
 const completedRef=useRef(completed);
 const progressIdentity=useRef(`${card.request_id}:${card.draft_epoch??0}`);
 useEffect(()=>{
  const identity=`${card.request_id}:${card.draft_epoch??0}`;
  const reset=progressIdentity.current!==identity;progressIdentity.current=identity;
  const stages=reconcileCompletedSteps(completedRef.current,savedSteps(),reset);
  completedRef.current=stages;setCompleted(stages);
 },[card.request_id,card.version,card.draft_epoch]);
 const register=useCallback((stage:string)=>{
  registrations.current.set(stage,(registrations.current.get(stage)??0)+1);
  setRegistered(s=>s.includes(stage)?s:[...s,stage]);
  return()=>{const remaining=(registrations.current.get(stage)??1)-1;registrations.current.set(stage,remaining);if(!remaining)setRegistered(s=>s.filter(v=>v!==stage));};
 },[]);
 const complete=useCallback((...stages:string[])=>{
  const next=Array.from(new Set([...completedRef.current,...stages]));
  if(next.length===completedRef.current.length)return;
  completedRef.current=next;setCompleted(next);saveDraft({completed_stages:next,...(stages.includes('selected')?{selection_reviewed:true}:{})});
  if(next.includes('trade'))finishTask?.();
 },[saveDraft]);
 const invalidate=useCallback((...stages:string[])=>{
  const next=completedRef.current.filter(stage=>!stages.includes(stage));
  if(next.length===completedRef.current.length)return;
  completedRef.current=next;setCompleted(next);saveDraft({completed_stages:next});
 },[saveDraft]);
 const taskTitle=card.origin_kind==='positions'?'我的持仓与赎回':titles[card.command.kind];
 const order=stepOrder(card.command.kind);
 const active=activeStep(order,registered,completed);
 const shown=shownStep(order,registered,completed);
 const nodes=progressNodes(order,completed);
 const stagedWorkflow=['planning','recommend','purchase','positions','redeem'].includes(card.command.kind);
 // Follow the active step after a reply or manual advance, without remounting
 // the form (which would discard unsaved inputs and verification state).
 useEffect(()=>{
  if(disabled||!expanded||card.closed||card.paused)return;
  const target=card.pending_backtrack?'[data-wealth-backtrack-confirm]':'[data-wealth-active="true"]';
  const frame=requestAnimationFrame(()=>{
   const element=root.current?.querySelector<HTMLElement>(target);
   if(!element)return;
   const workbench=element.closest<HTMLElement>('.nova-task-workbench');
   if(workbench){
    workbench.scrollTop+=element.getBoundingClientRect().top-workbench.getBoundingClientRect().top;
   }else element.scrollIntoView({block:'start'});
  });
  return()=>cancelAnimationFrame(frame);
 },[active,card.instruction?.id,card.pending_backtrack?.token,disabled,expanded,card.closed,card.paused]);
 const backtrack=(stage:string)=>{void queueNovaWealthWrite(card.task_id,()=>updateNovaWealthCard(current.current,{backtrack_stage:stage})).then(onUpdated).catch(e=>setError(wealthRequestFailure(e)));};
 const decideBacktrack=(accepted:boolean)=>{if(!card.pending_backtrack)return;void updateNovaWealthCard(current.current,{backtrack_token:card.pending_backtrack.token,accept_backtrack:accepted}).then(onUpdated).catch(e=>setError(wealthRequestFailure(e)));};
 const persist=async(id:string)=>{
  await flushNovaWealthView(card.task_id);
  const cards=await updateNovaWealthCard(current.current,{execution_plan_id:id});
  const next=cards.find(c=>c.task_id===card.task_id);if(next)current.current=next;
  onUpdated(cards);
 };
 // 整体规划与目标产品推荐是两张独立的卡：改变办理方式即关闭本卡、新开另一种卡。
 const switchWorkflow=async(target:'planning'|'recommend')=>{
  const label=target==='planning'?'理财规划':'目标产品推荐';
  if(!await confirm(`改为${label}？`,`将关闭当前卡片并新开一张${label}卡；当前卡上的选择和输入不会带过去。`,`改为${label}`))return;
  try{await flushNovaWealthView(card.task_id);onUpdated(await updateNovaWealthCard(current.current,{switch_to:target}));}
  catch(e){setError(wealthRequestFailure(e));}
 };
 // 银行操作返回后重新读取卡片，让“方案已提交”等服务端状态立即反映到卡上。
 // 推荐申购卡与规划卡的表单由服务端持有：卡上每个控件的改动都走统一修改接口，与 NOVA 的写入是同一张卡。
 const cardType=({planning:'wealth_planning',recommend:'wealth_purchase',purchase:'wealth_purchase',positions:'wealth_redemption',
   redeem:'wealth_redemption',returns:'wealth_returns',detail:'wealth_view'} as Record<string,string>)[card.command.kind]??null;
 const changeCard=useCallback((changes:Record<string,unknown>)=>{
  // Apply consecutive edits to the latest acknowledged version of the same card.
  return queueNovaWealthWrite(current.current.task_id,async()=>{
   if(!cardType)return;
   setError('');
   try{
    const result=await trackCardSave(changeNovaTaskCard(current.current.nova_session_id,cardType,current.current.task_id,current.current.version,changes as never,crypto.randomUUID(),90000));
    const cards=(result as unknown as {wealth_cards?:Card[]}).wealth_cards;
    const next=cards?.find(c=>c.task_id===current.current.task_id);if(next)current.current=next;
    if(cards)onUpdated(cards);
   }catch(e){
    const message=wealthRequestFailure(e);
    if(changes.advance!=='next_step'||cardType!=='wealth_planning')setError(message);
    const cards=await getNovaWealthCards(current.current.nova_session_id).catch(()=>null);
    const next=cards?.find(c=>c.task_id===current.current.task_id);
    if(next&&cards&&next.version>=current.current.version){current.current=next;onUpdated(cards);}
    return message;
   }
  });
 },[cardType,onUpdated]);
 const activity=()=>{setRevision(n=>n+1);onActivity();void getNovaWealthCards(current.current.nova_session_id).then(onUpdated).catch(()=>{});};
 const restoredCashField=card.view_context?.cash_field;
 const {products,amounts_yuan}=restoreWealthInputs(card.command,card.view_context);
 const restoredSearch=card.view_context?.search_request_id===card.request_id?card.view_context:undefined;
 const command={...card.command,products,cash_field:restoredCashField==='investment'?'invest' as const:restoredCashField??card.command.cash_field,
  name_query:restoredSearch?.search_mode==='name'?restoredSearch.name_query:restoredSearch?.search_mode==='category'?null:card.command.name_query,
  category:restoredSearch?.search_mode==='category'?restoredSearch.search_category:card.command.category,
  cash_yuan:card.view_context?.cash_yuan??card.command.cash_yuan,
  amounts_yuan};
 return <WealthStepContext.Provider value={{taskId:card.task_id,instruction:card.instruction?.id===restoredInstruction.current?undefined:card.instruction,draft:saveDraft,completed,active,register,complete,invalidate,backtrack,reopenedStage:card.reopen_stage,shown}}><WealthFormOptionsContext.Provider value={card.form_options}><section ref={root} id={`nova-wealth-${card.task_id}`} className="nova-wealth-card wealth-page" aria-label={taskTitle}>
  <div className="nova-wealth-task-head"><div><h3>{taskTitle}</h3><small>{card.paused?'已暂停':card.closed?'草稿已放弃':readOnly?'比赛模拟 · 查询结果':completed.includes('trade')?'比赛模拟 · 已完成':card.execution_submitted?'比赛模拟 · 已提交，待核对结果':'比赛模拟 · 待本人核对'}</small></div><button className="secondary" onClick={()=>setExpanded(v=>!v)}>{expanded?'折叠':'展开'}</button>{!card.closed&&!card.execution_plan_id&&<button className="nova-card-remove" aria-label="移除理财草稿" disabled={disabled} onClick={async()=>{if(await confirm('移除理财草稿？','移除这个未提交的理财草稿，不会删除已有成交。','确认移除'))void updateNovaWealthCard(current.current,{closed:true}).then(onUpdated).catch(e=>setError(wealthRequestFailure(e)));}}>×</button>}</div>
  {/* 回到之前的步骤统一点进度条上已完成的节点（会先确认回退，未提交的方案随之失效），卡上不再单独提供“修改未提交方案”。 */}
  {/* 不再提供“更多操作”菜单；已暂停的旧卡片仍可在这里恢复，避免卡住。 */}
  {!card.closed&&card.paused&&<button className="secondary" disabled={disabled} onClick={()=>void updateNovaWealthCard(current.current,{paused:false}).then(onUpdated).catch(e=>setError(wealthRequestFailure(e)))}>恢复并重新核对</button>}
  {error&&<p role="alert">{error}</p>}
  {!card.closed&&!card.paused&&stagedWorkflow&&registered.length>0&&<ol className="nova-wealth-progress" aria-label="办理进度">{nodes.map((node,index)=><li key={node.stage} className={`is-${node.state}`} aria-current={node.state==='current'?'step':undefined}>
   <button type="button" disabled={node.state!=='done'||disabled||!!card.pending_backtrack} title={node.state==='done'?`回到“${node.label}”重新填写，之后的步骤需要重新填写`:node.state==='todo'?'请先完成当前步骤':undefined} onClick={()=>backtrack(node.stage)}><span className="nova-wealth-progress-dot">{node.state==='done'?'✓':index+1}</span><span className="nova-wealth-progress-label">{node.label}</span></button>
  </li>)}</ol>}
  {card.closed?<p>{card.switched_to?'已改为另一种办理方式，请在新开的卡片中继续。':'草稿已放弃；已有成交记录保持。'}</p>:card.paused?<p>后续步骤已暂停。已成交和已到账资金保留；恢复后重新核对，不复用旧确认或验证码。</p>:<div hidden={disabled||!expanded}>
   {card.parent_task_id&&<p>这是原任务的可选查看步骤，原选择和输入已保留。<button className="secondary" onClick={()=>document.getElementById(`nova-wealth-${card.parent_task_id}`)?.scrollIntoView({behavior:'smooth',block:'start'})}>返回原任务</button></p>}
   <fieldset disabled={!!card.pending_backtrack}>{card.command.kind==='clarify'?<p>{card.command.question}</p>:recovered?<RecoveredPlan id={recovered} onPrepared={persist} onActivity={activity} onCompleted={finishTask ?? undefined}/>:<Wealth agentVisible={!collapsed&&expanded&&!disabled} accounts={[]} revision={revision} onActivity={activity} userId={userId} agentCommand={command} agentContext={card.context_id} agentTaskId={card.task_id} agentRequestId={card.request_id} agentSelection={card.view_context?.selected_products} onSwitchWorkflow={inWorkspace?undefined:target=>void switchWorkflow(target)} agentCard={cardType?card:undefined} onCardChange={cardType?changeCard:undefined} agentReassess={card.reassess_open} agentRiskAnswers={card.view_context?.risk_answers} onView={saveDraft} onPrepared={persist}/>}</fieldset>
  </div>}
  {card.pending_backtrack&&<Modal className="nova-confirm-overlay" scope="wealth wealth-page"
    onDismiss={()=>decideBacktrack(false)} dismissDisabled={disabled}><section role="dialog" aria-modal="true" aria-label="确认回退步骤" className="wealth-step-card" data-wealth-backtrack-confirm><h4>回到“{card.pending_backtrack.label}”？</h4><p>将重新处理：{card.pending_backtrack.invalidated.map(s=>stepLabels[s]??s).join(' → ')}。</p><p>受影响的后续输入、建议和旧交易确认将重置，需要重新填写和核对。其他无依赖的选择保留；已成交或已到账阶段不能回退。</p><button disabled={disabled} onClick={()=>decideBacktrack(false)}>取消，保留当前步骤</button><button disabled={disabled} onClick={()=>decideBacktrack(true)}>确认回退并重置</button></section></Modal>}
 </section></WealthFormOptionsContext.Provider></WealthStepContext.Provider>;
}
