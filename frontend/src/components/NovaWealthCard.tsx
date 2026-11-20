import {useNovaPresentation,useTaskCompletion} from './NovaTaskPresentation';
import Modal from './Modal';
import {WealthStepContext} from './Wealth/AgentStepCard';
import {useEffect,useRef,useState,useCallback} from 'react';
import type {NovaWealthCard as Card} from '../services/nova';
import {updateNovaWealthCard,saveNovaWealthView,flushNovaWealthView,getNovaWealthCards,changeNovaTaskCard} from '../services/nova';
import * as w from '../services/wealth';
import Wealth from './Wealth';
import PlanExecution from './Wealth/PlanExecution';
import {wealthRequestFailure} from '../utils/wealthFeedback';
import './Wealth/novaWealth.css';
import {stepOrder,activeStep,shownStep,progressNodes,stepLabels,reconcileCompletedSteps} from './Wealth/stepFlow';
import {restoreWealthInputs} from './Wealth/restoreInputs';
import {WealthFormOptionsContext} from './Wealth/formOptions';

const titles:Record<Card['command']['kind'],string>={assets:'理财资产',positions:'我的持仓',returns:'理财收益',detail:'产品详情',compare:'产品比较',assessment:'本人风险评估',recommend:'目标产品推荐',planning:'理财规划',purchase:'申购',redeem:'赎回',resume:'恢复理财任务',abandon:'放弃草稿',clarify:'补充理财需求'};

/** Resumes bank references, never replays a chat message as a trade. */
function RecoveredPlan({id,onPrepared,onActivity}:{id:string;onPrepared:(id:string)=>Promise<void>;onActivity:()=>void}){
 const finishTask=useTaskCompletion();
 const [plan,setPlan]=useState<w.Plan|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 useEffect(()=>{let live=true;void w.get<w.Plan>(`/plans/${id}/progress`).then(p=>{if(live)setPlan(p);}).catch(e=>{if(live)setError(wealthRequestFailure(e));});return()=>{live=false;};},[id]);
 const continued=useRef(false);
 const continuePurchase=async()=>{
  if(!plan||busy||continued.current)return;continued.current=true;setBusy(true);setError('');
  try{
   const result=await w.post<{plan:w.PortfolioPlan;prepared:w.PreparedPortfolio}>(`/plans/${plan.plan_id}/continue-purchase`,{version:plan.version});
   if(result.prepared.execution_plan&&result.prepared.execution_plan_id){await onPrepared(result.prepared.execution_plan_id);setPlan(result.prepared.execution_plan);}
   else setError('实际到账已核实，当前不需要继续申购。');
  }catch(e){setError(`${wealthRequestFailure(e)} 已到账资金保留为现金。`);continued.current=false;}
  finally{setBusy(false);onActivity();}
 };
 const needsPurchase=plan?.stage==='SELL'&&!!(plan as w.Plan&{portfolio_plan?:w.PortfolioPlan}).portfolio_plan?.planning;
 return <section><p>已恢复原银行方案；以原操作号核对结果，不重新下单。</p>{error&&<p role="alert">{error}</p>}
  {plan&&<PlanExecution key={`${plan.plan_id}:${plan.version}`} plan={plan} onActivity={onActivity} onCompleted={()=>{if(needsPurchase)void continuePurchase();else finishTask?.();}}/>}
  {needsPurchase&&plan?.items.length&&plan.items.every(i=>i.status==='SETTLED')?<button disabled={busy} onClick={()=>void continuePurchase()}>{busy?'正在核实实际到账…':'核实到账后继续申购（独立确认及第二次MFA）'}</button>:null}
 </section>;
}

export default function NovaWealthCard({card,userId,disabled,onUpdated,onActivity}:{card:Card;userId:string;disabled:boolean;onUpdated:(cards:Card[])=>void;onActivity:()=>void}){
 const {confirm}=useNovaPresentation();
 const finishTask=useTaskCompletion();
 const readOnly=['assets','positions','returns','detail','compare'].includes(card.command.kind)&&!card.execution_plan_id;
 const [expanded,setExpanded]=useState(true),[revision,setRevision]=useState(0),[error,setError]=useState('');
 // A newly prepared plan stays in the live shared component. Only a remount restores it.
 const [recovered]=useState(card.execution_plan_id);
 const restoredInstruction=useRef(card.instruction?.id);
 const current=useRef(card);current.current=card;
 const root=useRef<HTMLElement|null>(null);
 const viewDraft=useRef(card.view_context??{visible_products:[],selected_products:[]});
 const saveDraft=useCallback((patch:Record<string,unknown>)=>{viewDraft.current={...viewDraft.current,...patch};if(Array.isArray(patch.completed_stages)){completedRef.current=patch.completed_stages as string[];setCompleted(completedRef.current);}void saveNovaWealthView(current.current,viewDraft.current).catch(()=>{});},[]);
 const [registered,setRegistered]=useState<string[]>([]);
 const registrations=useRef(new Map<string,number>());
 const [completed,setCompleted]=useState<string[]>(card.view_context?.completed_stages??[]);
 const completedRef=useRef(completed);
 const progressIdentity=useRef(`${card.request_id}:${card.draft_epoch??0}`);
 useEffect(()=>{
  const identity=`${card.request_id}:${card.draft_epoch??0}`;
  const reset=progressIdentity.current!==identity;progressIdentity.current=identity;
  const stages=reconcileCompletedSteps(completedRef.current,card.view_context?.completed_stages??[],reset);
  // 卡片内容以服务端为准（本人与 NOVA 的修改都已写进卡片）；本地只保留进度。
  viewDraft.current={...(card.view_context??{visible_products:[],selected_products:[]}),completed_stages:stages};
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
  completedRef.current=next;setCompleted(next);saveDraft({completed_stages:next});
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
 // Follow the active step after a reply or manual advance, without remounting
 // the form (which would discard unsaved inputs and verification state).
 useEffect(()=>{
  if(disabled||!expanded||card.closed||card.paused)return;
  const target=card.pending_backtrack?'[data-wealth-backtrack-confirm]':'[data-wealth-active="true"]';
  const frame=requestAnimationFrame(()=>root.current?.querySelector<HTMLElement>(target)?.scrollIntoView({block:'start'}));
  return()=>cancelAnimationFrame(frame);
 },[active,card.instruction?.id,card.pending_backtrack?.token,disabled,expanded,card.closed,card.paused]);
 const backtrack=(stage:string)=>{void updateNovaWealthCard(current.current,{backtrack_stage:stage}).then(onUpdated).catch(e=>setError(wealthRequestFailure(e)));};
 const decideBacktrack=(accepted:boolean)=>{if(!card.pending_backtrack)return;void updateNovaWealthCard(current.current,{backtrack_token:card.pending_backtrack.token,accept_backtrack:accepted}).then(onUpdated).catch(e=>setError(wealthRequestFailure(e)));};
 const persist=async(id:string)=>{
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
 const changeCard=useCallback(async(changes:Record<string,unknown>)=>{
  if(!cardType)return;
  setError('');
  try{
   await flushNovaWealthView(current.current.task_id);
   const result=await changeNovaTaskCard(current.current.nova_session_id,cardType,current.current.task_id,current.current.version,changes as never,crypto.randomUUID(),90000);
   const cards=(result as unknown as {wealth_cards?:Card[]}).wealth_cards;
   const next=cards?.find(c=>c.task_id===current.current.task_id);if(next)current.current=next;
   if(cards)onUpdated(cards);
  }catch(e){setError(wealthRequestFailure(e));}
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
  {!card.closed&&!card.paused&&registered.length>0&&<ol className="nova-wealth-progress" aria-label="办理进度">{nodes.map((node,index)=><li key={node.stage} className={`is-${node.state}`} aria-current={node.state==='current'?'step':undefined}>
   <button type="button" disabled={node.state!=='done'||disabled||!!card.pending_backtrack} title={node.state==='done'?`回到“${node.label}”重新填写，之后的步骤需要重新填写`:node.state==='todo'?'请先完成当前步骤':undefined} onClick={()=>backtrack(node.stage)}><span className="nova-wealth-progress-dot">{node.state==='done'?'✓':index+1}</span><span className="nova-wealth-progress-label">{node.label}</span></button>
  </li>)}</ol>}
  {card.closed?<p>{card.switched_to?'已改为另一种办理方式，请在新开的卡片中继续。':'草稿已放弃；已有成交记录保持。'}</p>:card.paused?<p>后续步骤已暂停。已成交和已到账资金保留；恢复后重新核对，不复用旧确认或验证码。</p>:<div hidden={disabled||!expanded}>
   {card.parent_task_id&&<p>这是原任务的可选查看步骤，原选择和输入已保留。<button className="secondary" onClick={()=>document.getElementById(`nova-wealth-${card.parent_task_id}`)?.scrollIntoView({behavior:'smooth',block:'start'})}>返回原任务</button></p>}
   <fieldset disabled={!!card.pending_backtrack}>{card.command.kind==='clarify'?<p>{card.command.question}</p>:recovered?<RecoveredPlan id={recovered} onPrepared={persist} onActivity={activity}/>:<Wealth accounts={[]} revision={revision} onActivity={activity} userId={userId} agentCommand={command} agentContext={card.context_id} agentTaskId={card.task_id} agentRequestId={card.request_id} agentSelection={card.view_context?.selected_products} onSwitchWorkflow={target=>void switchWorkflow(target)} agentCard={cardType?card:undefined} onCardChange={cardType?changeCard:undefined} agentReassess={card.reassess_open} agentRiskAnswers={card.view_context?.risk_answers} onView={saveDraft} onPrepared={persist}/>}</fieldset>
  </div>}
  {card.pending_backtrack&&<Modal className="nova-confirm-overlay" scope="wealth wealth-page"><section role="dialog" aria-modal="true" aria-label="确认回退步骤" className="wealth-step-card" data-wealth-backtrack-confirm><h4>回到“{card.pending_backtrack.label}”？</h4><p>将重新处理：{card.pending_backtrack.invalidated.map(s=>stepLabels[s]??s).join(' → ')}。</p><p>受影响的后续输入、建议和旧交易确认将重置，需要重新填写和核对。其他无依赖的选择保留；已成交或已到账阶段不能回退。</p><button disabled={disabled} onClick={()=>decideBacktrack(false)}>取消，保留当前步骤</button><button disabled={disabled} onClick={()=>decideBacktrack(true)}>确认回退并重置</button></section></Modal>}
 </section></WealthFormOptionsContext.Provider></WealthStepContext.Provider>;
}
