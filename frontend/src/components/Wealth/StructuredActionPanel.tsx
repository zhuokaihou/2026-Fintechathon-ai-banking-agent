import {focusWorkspaceTarget} from '../../utils/workspaceFocus';
import type {ReactNode} from 'react';
import WorkspaceTabs from '../WorkspaceTabs';
import type { ManualPrefill } from '../../services/manualPrefill';
import AgentStepCard,{WealthStepContext,useStepInstruction,useStepReady,useStepVisible,PICKING_STAGES} from './AgentStepCard';
import {isWealthReadCommand,type NovaWealthView,type NovaWealthCommand,type NovaWealthCard} from '../../services/nova';
import {ManualDraftStore} from '../../services/wealthManualDraft';
import {emptyProductSelection,selectRefs,displayedShare,type ProductSelectionState} from './productSelection';
import {wealthFeedback,wealthRequestFailure} from '../../utils/wealthFeedback';
import {useEffect,useState,useRef,useCallback,useMemo,useContext} from 'react';
import * as w from '../../services/wealth';
import {sendAction} from '../../services/wealthActions';
import type {ActionName,ActionResult,ActionRequest} from '../../services/wealthActions';
import PositionTable from './PositionTable';
import {holdingsSelection} from './holdingsSelection';
import ReturnsView from './ReturnsView';
import type {ReturnsPreviewSource} from './ReturnsView';
import {currentTableState} from './tableState';
import {positionTableData} from './tableData';
import SingleTradePreview from './SingleTradePreview';
import TargetPurchase from './TargetPurchase';
import PlanningCashInput from './PlanningCashInput';
import {planningSelectionHint} from './planningSelectionHint';
import {planningCash,availablePlanningCash,type CashDraft} from './planningCash';
import RedemptionDialog from './RedemptionDialog';

import ProductDetail from './ProductDetail';
import type {ProductDetailData,ProductDetailLoader} from './ProductDetail';
import ProductComparison,{comparisonRows} from './ProductComparison';
import type {ComparisonLoader} from './ProductComparison';
import {WealthActionSession} from '../../services/wealthActionSession';
import type {WealthReturns} from '../../services/wealthReturns';
import {beijingTime} from '../../utils/time';
import ProductPicker from './ProductPicker';
import {readCandidateGroup,assertCurrentCandidates,sameCandidateFilter,replaceCandidateGroup} from '../../services/wealthCandidates';
import {readPortfolioPlan,planProductSelection} from '../../services/wealthPortfolioReview';
import {agentCommandKey} from './stepFlow';
import StructuredPortfolioReview from './StructuredPortfolioReview';
import './structuredActions.css';
import {manualDrafts,agentDrafts,draftScope} from '../../services/wealthManualDraft';
import {useManualDraft} from './useManualDraft';
import {useWealthChoices} from './formOptions';
const wealthTabs = [['planning', '理财规划'], ['target', '目标产品推荐'], ['holdings', '持仓与收益'], ['products', '产品查询与比较']] as const;
type WealthTab = typeof wealthTabs[number][0];
const isPurchaseTab = (tab: WealthTab) => tab === 'planning' || tab === 'target';
const wealthPanelId = (tab: WealthTab) => 'wealth-panel-' + (isPurchaseTab(tab) ? 'purchase' : tab);
type ResultSlot='planning'|'positions'|'returns'|'product'|'redemption'|'comparison';
const resultSlot=(action:ActionName):ResultSlot=>action==='list_positions'?'positions':action==='show_wealth_returns'?'returns':action==='show_product_detail'?'product':action==='preview_redemption'?'redemption':action==='compare_products'?'comparison':'planning';
const resultTitles:Record<ResultSlot,string>={planning:'规划与推荐结果',positions:'持仓查询结果',returns:'收益查询结果',product:'产品资料查询结果',redemption:'赎回核对结果',comparison:'产品比较结果'};
interface Page {rows:w.PositionRow[];page:number;pages:number;total:number;object_type:'positions';table_data:w.PositionTableData;snapshot_id:string}
interface Converted {preview:w.Preview;resolved_units:string;holding_ratio:string;estimated_market_value_fen:number;estimated_fee_fen:number;estimated_net_cash_fen:number;notice:string}
/** 方案生成后银行事实变化导致原方案失效的错误码：须按最新事实重新生成方案，而不是重试同一方案。 */
const STALE_PLAN_FACTS=['PORTFOLIO_FACTS_STALE','PORTFOLIO_HOLDING_PERMISSION_STALE'];

export default function StructuredActionPanel({userId,revision,onActivity,agentVisible=true,agentCommand,agentContext,agentTaskId,agentRequestId,agentSelection,onSwitchWorkflow,agentCard,onCardChange,onView,onPrepared,manualHandoff,workspaceActions}:{userId:string;revision:number;onActivity:()=>void;agentVisible?:boolean;agentCommand?:NovaWealthCommand;agentContext?:string;agentTaskId?:string;agentRequestId?:string;agentSelection?:NovaWealthView['selected_products'];onSwitchWorkflow?:(target:'planning'|'recommend')=>void;agentCard?:NovaWealthCard;onCardChange?:(changes:Record<string,unknown>)=>Promise<string|undefined>;onView?:(view:Partial<NovaWealthView>)=>void;onPrepared?:(id:string)=>Promise<void>;manualHandoff?:ManualPrefill;workspaceActions?:ReactNode}){
  const [browseTab, setBrowseTab] = useState<'holdings' | 'products' | null>(null);
  const [manualPeriod, setManualPeriod] = useState<NovaWealthCommand['period']>('day');
  const [handoffComparison, setHandoffComparison] = useState<NovaWealthCommand['products']>();
  const [researchId, setResearchId] = useState('');
  const [manualFocus, setManualFocus] = useState(0);
  const [draftStore]=useState(()=>agentCommand?new ManualDraftStore():manualDrafts);
  const searchModes=useWealthChoices('search_mode'),categories=useWealthChoices('category');
  useEffect(()=>{if(!agentTaskId||draftStore===manualDrafts)return;agentDrafts.set(agentTaskId,draftStore);return()=>{if(agentDrafts.get(agentTaskId)===draftStore)agentDrafts.delete(agentTaskId);};},[agentTaskId,draftStore]);
  const commandApplied=useRef<string|null>(null);
  const [facts,setFacts]=useState<{owner:string;assets:w.Assets;products:w.Product[];tasks:w.WealthTask[];accountId:string}|null>(null);
  const ready=facts?.owner===userId?facts:null;
  const needsCatalogue = !agentCommand || agentCommand.kind === 'compare' || !isWealthReadCommand(agentCommand.kind);
  const contextId=ready?.assets.context_id??'legacy-v1';
  const shared=useManualDraft(ready?draftScope(userId,contextId,ready.assets.cash.map(a=>a.account_id)):null,contextId,draftStore);
  const [candidateGroups,setCandidateGroups]=shared('candidateGroups');
  const steps=useContext(WealthStepContext);
  useStepReady('match',candidateGroups.length>0);
  const [candidateSelection,setCandidateSelection]=shared('candidateSelection');
  const [mode,setMode]=shared('mode');const [category,setCategory]=shared('category');
  const [nameQuery,setNameQuery]=shared('nameQuery');
  const [portfolio,setPortfolio]=shared('portfolio');
  const [planningBaseline,setPlanningBaseline]=useState<w.PortfolioPlan|null>(()=>portfolio&&!portfolio.reasons.includes('PLANNING_CASH_BUDGET_V1')?portfolio:null);
  const [selectionAttempted,setSelectionAttempted]=useState(false);
  const [ratios,setRatios]=shared('ratios');
  const [reviewing,setReviewing]=useState(false);
  const [executionActive,setExecutionActive]=useState(false);
  useEffect(()=>{setExecutionActive(false);},[userId,contextId]);
  const [cashDraft,setCashDraft]=useState<CashDraft>({field:'reserve',text:''});
  const cashEdit=useRef({focused:false,dirty:false,writes:0});
  // 本人最近一次写回卡片的规划资金：模型修改卡片时，只有模型真的改了规划资金才覆盖表单，避免冲掉本人尚未保存的输入。
  const savedCash=useRef<CashDraft|null>(null);

  const availableCash=availablePlanningCash(ready?.assets.cash??[]);
  const currentHoldings=ready?.assets.asset_summary?.positions_market_value_fen??null;
  const cashBudget=currentHoldings===null?null:planningCash(availableCash,cashDraft,currentHoldings);
  useEffect(()=>{setPlanningBaseline(null);setSelectionAttempted(false);},[userId,contextId,ready?.assets.asset_summary?.snapshot_id]);
  const poolHint=planningSelectionHint(planningBaseline?.context_id===contextId?planningBaseline:null,cashBudget?.reserve??null,candidateSelection.items.map(i=>i.candidate.bucket));

  useEffect(()=>{cashEdit.current={focused:false,dirty:false,writes:0};setCashDraft({field:'reserve',text:''});setReviewing(false);},[userId,contextId,agentCard?.draft_epoch]);
  useEffect(()=>{setReviewing(false);},[availableCash]);
  const [results,setResults]=useState<Partial<Record<ResultSlot,ActionResult>>>({});
  const [pending,setPending]=useState<ResultSlot|null>(null);const [reading,setReading]=useState(true);const [reload,setReload]=useState(0);const busy=pending!==null||reading;
  const [activityNotice,setActivityNotice]=useState('');
  const [redemptionRows,setRedemptionRows]=useState<w.PositionRow[]|null>(null);
  const [manualRedemptionInputs,setManualRedemptionInputs]=useState<NovaWealthView['redemption_inputs']>();
  const [actionErrors,setActionErrors]=useState<Partial<Record<ResultSlot,string>>>({});const [error,setError]=useState('');
  const fail=(slot:ResultSlot,message:string)=>setActionErrors(current=>({...current,[slot]:message}));
  const scope=useRef<string|null>(null);
  const factScope=useRef<string|null>(null);
  // Catalogue labels are static display data, never purchase permission.
  // Every action still uses current server risk/rules/scope and bank facts.
  const displayCatalogue=useRef<{user:string;context:string;products:w.Product[]}|null>(null);
  const catalogueRequest=useRef<{scope:string;promise:Promise<w.Product[]>}|null>(null);
  const client=useRef(new WealthActionSession(request=>sendAction(request,agentTaskId)));const latestRequest=useRef(0);
  useEffect(()=>()=>client.current.setContext(null),[]);
  const [detailView,setDetailView]=useState<{id:string;version:number;period?:NovaWealthView['chart_period']}|null>(null);const [compareView,setCompareView]=useState(false);
  const [workflow,setWorkflow]=shared('workflow');
  const workspaceTab = browseTab ?? workflow;
  const manualCommand = manualHandoff?.task.command as NovaWealthCommand | undefined;
  const manualPurchase = manualCommand?.kind === 'purchase' || manualCommand?.kind === 'recommend' ? manualCommand : undefined;
  const manualAmounts = manualPurchase
    ? (manualHandoff?.task.view_context as NovaWealthView | undefined)?.amounts_yuan
      ?? Object.fromEntries((manualPurchase.products??[]).map((product,index)=>[product.product_id,manualPurchase.amounts_yuan?.[index]??'']))
    : undefined;
  // 套用模型修改时读取卡上当前的候选与检索条件（不作为副作用依赖，避免本人每次勾选都重新套用）。
  const groupsRef=useRef(candidateGroups);groupsRef.current=candidateGroups;
  const baselineRef=useRef(planningBaseline);baselineRef.current=planningBaseline;
  const filterRef=useRef({category,nameQuery});filterRef.current={category,nameQuery};
  // 聊天中的推荐申购卡与规划卡由服务端持有表单：本组件按卡片渲染，控件改动发到统一修改接口。
  const serverForm=!!agentCard&&!!onCardChange&&['recommend','purchase','planning'].includes(agentCard.command.kind);
  // 赎回卡、收益卡、产品详情卡同样由卡片持有表单状态：持仓列表、勾选、逐只输入、统计周期、观察范围。
  const redeemForm=!!agentCard&&!!onCardChange&&['positions','redeem'].includes(agentCard.command.kind);
  const displayForm=!!agentCard&&!!onCardChange&&['returns','detail'].includes(agentCard.command.kind);
  const [savingSelection,setSavingSelection]=useState(false);
  const [planningReviewPending,setPlanningReviewPending]=useState(false);
  const planningReviewLock=useRef(false);
  useStepReady('budget',serverForm&&agentCard?.command.kind==='planning'&&!!agentCard.form?.portfolio);
  useEffect(()=>{
    if(!serverForm||!agentCard||!ready)return;
    const form=agentCard.form??{};const view=agentCard.view_context??{visible_products:[],selected_products:[]};
    let groups:w.CandidateGroup[]=[];
    // 换批后不在当前候选里的已选产品：仍计入已选，资料由服务端随卡片保存，不在候选中重新显示。
    let kept:w.ProductCandidate[]=[];
    try{groups=(form.candidate_groups??[]).map(readCandidateGroup);
      if(form.selected_families?.length)kept=readCandidateGroup({status:'ok',bucket:null,filter:{mode:'general'},items:form.selected_families}).items;}
    catch(e){setError(wealthRequestFailure(e));}
    setWorkflow(agentCard.command.kind==='planning'?'planning':'target');
    setCandidateGroups(groups);
    if(!savingSelection)setCandidateSelection(selectRefs(emptyProductSelection(contextId),[...groups.flatMap(g=>g.items),...kept],view.selected_products??[]));
    setMode(view.search_mode??(view.name_query?'name':'category'));setNameQuery(view.name_query??'');setCategory(view.search_category??'');
    const edit=cashEdit.current;
    if(!edit.focused&&!edit.dirty&&!edit.writes&&!planningReviewLock.current)
      setCashDraft({field:view.cash_field??'reserve',text:view.cash_yuan??''});
    try{
      setPlanningBaseline(form.baseline?readPortfolioPlan(form.baseline,contextId):null);
      const plan=form.portfolio?readPortfolioPlan(form.portfolio,contextId):null;setPortfolio(plan);setReviewing(!!plan);
    }catch(e){setError(wealthRequestFailure(e));}
    setActionErrors(current=>({...current,planning:form.error??''}));
    client.current.adopt(agentCard.action_session);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  },[serverForm,agentCard?.task_id,agentCard?.version,ready,contextId,savingSelection]);
  useEffect(()=>{
    if(!redeemForm||!agentCard)return;
    const page=agentCard.form?.positions_page;
    // 卡片上的持仓表按银行查询结果的完整结构给出，渲染查询结果时用到的字段都要齐全。
    if(page)setResults(current=>({...current,positions:{schema_version:'wealth-action-result-v1',request_id:agentCard.request_id,
      context_id:agentCard.context_id,session_id:agentCard.action_session?.session_id??'',session_version:agentCard.action_session?.version??0,
      action:'list_positions',status:'ok',message:agentCard.form?.error??'',data:page,required_fields:[],allowed_actions:[]}}));
    // 勾选状态要带上持仓表的范围编号，否则表格会把它当作别的范围而显示为未勾选。
    const tableScope=page?JSON.stringify([userId,contextId,(page as {table_data?:{scope_key?:string}}).table_data?.scope_key]):null;
    setPositionState(current=>({...current,...(tableScope?{scope:tableScope}:{}),
      selected:(agentCard.view_context?.selected_products??[]).map(item=>item.position_key).filter((key):key is string=>!!key)}));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  },[redeemForm,agentCard?.task_id,agentCard?.version,contextId]);
  /** 持仓勾选变化转成与模型相同的修改：勾选用 add，取消勾选用 remove。 */
  const holdingsChange=(next:{selected:string[]})=>{
    const before=new Set(positionState.selected),after=new Set(next.selected);
    const added=[...after].filter(key=>!before.has(key)).map(key=>({position_key:key}));
    const removed=[...before].filter(key=>!after.has(key)).map(key=>({position_key:key}));
    void (async()=>{
      if(removed.length)await onCardChange!({holdings:removed.slice(0,20),selection:'remove'});
      if(added.length)await onCardChange!({holdings:added.slice(0,20),selection:'add'});
    })();
  };
  const change=(changes:Record<string,unknown>)=>{void onCardChange?.(changes);};
  /** 勾选变化转成与模型相同的修改：加入或换份额用 add，取消勾选用 remove。 */
  const selectionChange=(next:ProductSelectionState)=>{
    setCandidateSelection(next);setReviewing(false);setActionErrors(current=>({...current,planning:''}));
    if(!serverForm)return;
    const before=new Map(candidateSelection.items.map(i=>[i.candidate.family_id,i.share.product_id]));
    const after=new Map(next.items.map(i=>[i.candidate.family_id,i.share.product_id]));
    const added=[...after].filter(([family,id])=>before.get(family)!==id).map(([,id])=>({product_id:id}));
    const removed=[...before].filter(([family])=>!after.has(family)).map(([,id])=>({product_id:id}));
    const field=workflow==='planning'?'products':'items';
    if(!added.length&&!removed.length)return;
    setSavingSelection(true);
    void (async()=>{
      try{
        for(let i=0;i<removed.length;i+=4)if(await onCardChange!({[field]:removed.slice(i,i+4),selection:'remove'}))return;
        for(let i=0;i<added.length;i+=4)if(await onCardChange!({[field]:added.slice(i,i+4),selection:'add'}))return;
      }finally{setSavingSelection(false);}
    })();
  };
  const budgetChange=(draft:CashDraft)=>{
    const [whole,part='']=draft.text.split('.');
    return {budget_field:draft.field==='investment'?'invest':draft.field,budget_fen:Number(whole)*100+Number(part.padEnd(2,'0'))};
  };
  const cashChange=(next:CashDraft)=>{
    cashEdit.current.dirty=true;
    setCashDraft(next);setReviewing(false);setActionErrors(current=>({...current,planning:''}));
  };
  const cashBlur=()=>{
    const edit=cashEdit.current;
    edit.focused=false;
    if(!edit.dirty||planningReviewLock.current||!cashBudget)return;
    const [whole,fraction='']=cashDraft.text.split('.');
    const next={...cashDraft,text:`${whole}.${fraction.padEnd(2,'0')}`};
    setCashDraft(next);
    edit.dirty=false;
    if(serverForm){
      edit.writes++;
      void onCardChange!(budgetChange(next)).then(message=>{if(message&&cashEdit.current===edit)edit.dirty=true;})
        .finally(()=>{edit.writes--;});
    }
  };
  const hintKey=JSON.stringify(poolHint);
  // 卡上本人看到并能操作的内容写回卡片，模型读卡时看到同一份：候选按卡片（一只基金）排列并列出可切换的份额，
  // 已选产品、规划资金、候选池选择提示，以及进入配置核对后的配置建议。
  useEffect(()=>{
    if(!onView||!candidateGroups.length||serverForm)return;
    const timer=setTimeout(()=>{
      savedCash.current=cashDraft;
      onView({search_mode:mode==='name'?'name':'category',name_query:nameQuery,search_category:category,search_request_id:agentRequestId,
        visible_products:candidateGroups.flatMap(g=>g.items.map(c=>{const share=displayedShare(c,candidateSelection)??c.share_classes[0];
          return {product_id:share.product_id,product_version:share.product_version,name:c.name,bucket:c.bucket,family_id:c.family_id,
            shares:c.share_classes.map(s=>({product_id:s.product_id,product_version:s.product_version,share_class:s.share_class}))};})).slice(0,60),
        cash_field:cashDraft.field,cash_yuan:cashDraft.text,
        selected_products:candidateSelection.items.map(({candidate,share})=>({product_id:share.product_id,product_version:share.product_version,name:candidate.name,bucket:candidate.bucket,family_id:candidate.family_id})),
        selection_hint:workflow==='planning'?{description:poolHint.description,warning:poolHint.warning,required:poolHint.required,missing:poolHint.missing}:null,
        allocation:workflow==='planning'&&portfolio&&reviewing?{cash_residual_fen:portfolio.cash_residual_fen,
          buckets:portfolio.buckets.map(b=>({bucket:b.bucket,current_fen:b.current_fen,target_fen:b.target_fen,target_ratio:b.target_ratio})),
          positions:(portfolio.advised_positions??[]).slice(0,40).map(p=>({product_id:p.product_id,name:p.name,bucket:p.bucket,current_fen:p.current_fen,target_fen:p.target_fen,role:p.role}))}:null});
    },300);
    return()=>clearTimeout(timer);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  },[candidateGroups,candidateSelection,onView,cashDraft,mode,nameQuery,category,agentRequestId,workflow,hintKey,portfolio,reviewing]);
  const [positionState,setPositionState]=shared('positionTable');
  useEffect(()=>{const result=results.positions;if(!onView||redeemForm||result?.status!=='ok'||result.action!=='list_positions')return;
    const page=result.data as Page;onView(holdingsSelection(page.table_data.rows as w.PositionRow[],positionState.selected));
  },[results.positions,positionState.selected,onView]);
  const returnsRef=useRef<HTMLFieldSetElement>(null);
  const [inputMode]=shared('inputMode');const [value,setValue]=shared('value');const [,setTarget]=shared('target');
  const [confirm,setConfirm]=useState<Converted|null>(null);
  useEffect(()=>{
    // A previous preview must not remain actionable after changing its inputs or bank facts.
    setResults(current=>{const next={...current};delete next.redemption;return next;});
    setConfirm(null);
  },[positionState.selected,inputMode,value,revision,reload]);
  useEffect(()=>{let active=true;++latestRequest.current;setPending(null);setReading(true);setRedemptionRows(null);setError('');void Promise.all([w.get<w.Assets>('/assets'),w.get<{items:w.WealthTask[]}>('/tasks'),w.get<{selected:string;items:{context_id:string;account_id:string}[]}>('/contexts')]).then(async([assets,tasks,contexts])=>{
    if(agentContext&&assets.context_id!==agentContext)throw new Error('理财任务的账户范围已变化，请重新生成任务。');
    const context=assets.context_id??'legacy-v1';const cached=displayCatalogue.current;
    const requestScope=userId+':'+context;
    if(needsCatalogue&&!(cached?.user===userId&&cached.context===context) && catalogueRequest.current?.scope!==requestScope){
      const promise=w.get<w.Product[]>('/products').catch(e=>{if(catalogueRequest.current?.scope===requestScope)catalogueRequest.current=null;throw e;});
      catalogueRequest.current={scope:requestScope,promise};
    }
    const products=!needsCatalogue?[]:cached?.user===userId&&cached.context===context?cached.products:await catalogueRequest.current!.promise;
    if(!active)return;
    if(needsCatalogue)displayCatalogue.current={user:userId,context,products};
    draftStore.bind(draftScope(userId,assets.context_id??'legacy-v1',assets.cash.map(a=>a.account_id)),assets.context_id??'legacy-v1');
    const nextScope=draftScope(userId,assets.context_id??'legacy-v1',assets.cash.map(a=>a.account_id));
    if(factScope.current!==nextScope){setActivityNotice('');setDetailView(null);setCompareView(false);setResults({});setActionErrors({});setConfirm(null);setReviewing(false);client.current.setContext(null);}
    else if(assets.asset_summary){
      // After acceptance/cancellation/settlement, refresh already-open tables
      // from the complete bank read immediately, keeping their independent UI state.
      const assetScope=assets.asset_summary.asset_scope_id;
      const positions=positionTableData(assets,assetScope);
      const key=JSON.stringify([userId,assets.context_id??'legacy-v1',assetScope]);
      setPositionState(current=>currentTableState(current,key,positions.rows,row=>row.position_key));
      setResults(previous=>{
        const next={...previous};
        for(const [slot,table] of [['positions',positions]] as const){
          const old=next[slot];if(old?.status==='ok')next[slot]={...old,data:{...(old.data as Page),table_data:table,snapshot_id:assets.asset_summary!.snapshot_id,total:table.rows.length}};
        }
        return next;
      });
    }
    factScope.current=nextScope;
    client.current.setContext(assets.context_id??'legacy-v1');
    setFacts({owner:userId,assets,products,tasks:tasks.items,accountId:contexts.selected===context?contexts.items.find(c=>c.context_id===context)?.account_id??'':''});
  }).catch(()=>{if(active){client.current.setContext(null);setDetailView(null);setCompareView(false);setFacts(null);setError('账户资料读取失败，请重试。');}}).finally(()=>{if(active)setReading(false);});return()=>{active=false;};},[userId,revision,reload,agentContext,needsCatalogue]);
  useEffect(()=>{const refresh=()=>{if(document.visibilityState==='visible')setReload(n=>n+1);};window.addEventListener('focus',refresh);return()=>window.removeEventListener('focus',refresh);},[]);
  const blockedAccounts=ready?.tasks.filter(t=>!['COMPLETED','PARTIAL_COMPLETED','CANCELLED','FAILED'].includes(t.status)&&(t.control_mode!=='AGENT'||t.status==='PAUSED')).map(t=>t.account_id)??[];
  scope.current=ready?.assets.context_id??null;
  const controlKey=JSON.stringify(ready?.tasks.map(t=>[t.task_id,t.version,t.status,t.control_mode,t.owner_id]).sort()??[]);
  useEffect(()=>{
    ++latestRequest.current;setPending(null);setConfirm(null);setRedemptionRows(null);setReviewing(false);
    setResults(current=>{const next={...current};delete next.redemption;return next;});
    client.current.setContext(null);if(ready)client.current.setContext(contextId);
  },[controlKey,contextId]);
  const run=useCallback(async(action:ActionName,params:Record<string,unknown>,selection?:ActionRequest['selection_context'],throwOnError=false)=>{
    if(!ready||reading){if(throwOnError)throw new Error('银行事实正在加载，请等待完成后再准备预览。');return;}
    const slot=resultSlot(action);
    const latestDate=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date(ready.assets.business_at));
    if(action==='show_wealth_returns'&&typeof params.anchor_date==='string'&&params.anchor_date>latestDate){fail(slot,'未来还没有发生，不能查询未来收益。');return;}
    const requestNumber=++latestRequest.current;setPending(slot);setActionErrors(current=>({...current,[slot]:''}));
    try{const response=await client.current.request(action,params,selection);
      if(requestNumber!==latestRequest.current||scope.current!==(ready.assets.context_id??'legacy-v1')){if(throwOnError)throw new Error('账户范围或当前操作已变化，请重新读取方案后再准备预览。');return;}
      if(action==='plan_portfolio'&&response.status==='ok'){
        const plan=readPortfolioPlan(response.data,ready.assets.context_id??'legacy-v1');
        for(const group of plan.candidate_groups)assertCurrentCandidates(group,ready.products);
        setPortfolio(plan);if(!params.selected){setPlanningBaseline(plan);setSelectionAttempted(false);setCandidateGroups(plan.candidate_groups);}setReviewing(params.cash_reserve_fen!==undefined);
        setCandidateSelection(previous=>previous.items.length?previous:planProductSelection(plan));
        if(params.cash_reserve_fen!==undefined)steps?.complete('budget');
      }
      if(action==='revise_portfolio'&&response.status==='ok')setPortfolio(readPortfolioPlan(response.data,contextId));
      if(action==='recommend_products'&&response.status==='ok'){
        const group=readCandidateGroup(response.data);assertCurrentCandidates(group,ready.products);
        if(!sameCandidateFilter(group.filter,params.filter))throw new Error('推荐结果与当前筛选条件不一致，请重新查询。');
        setCandidateGroups(previous=>params.cursor||workflow==='planning'?replaceCandidateGroup(previous,group):[group]);
      }
      if(response.status==='ok'&&action==='list_positions'){
        const page=response.data as Page;const expected=ready.assets.asset_summary?.asset_scope_id;
        if(!page.table_data||page.table_data.object_type!=='positions'||page.table_data.scope_key!==expected)throw new Error('表格范围已变化，请刷新账户记录后重新查询。');
        const key=JSON.stringify([userId,contextId,page.table_data.scope_key]);
        setPositionState(current=>currentTableState(current,key,page.table_data.rows as w.PositionRow[],row=>row.position_key));
      }
      setResults(previous=>({...previous,[slot]:response}));return response;
    }catch(reason){const message=wealthRequestFailure(reason);if(scope.current===(ready.assets.context_id??'legacy-v1'))fail(slot,message);if(throwOnError)throw Object.assign(new Error(message),{code:(reason as {response?:{data?:{detail?:{code?:string}}}})?.response?.data?.detail?.code});}finally{if(requestNumber===latestRequest.current)setPending(null);}
  },[ready,reading,workflow]);
  useEffect(()=>{
    if(!agentCommand||!ready||reading||(!agentVisible&&['detail','compare'].includes(agentCommand.kind)))return;
    if(serverForm||redeemForm)return;  // 服务端已按卡片表单完成检索、持仓读取与选择
    const commandKey=agentCommandKey(agentTaskId,agentRequestId);
    if(commandApplied.current===commandKey)return;
    commandApplied.current=commandKey;
    const cmd=agentCommand;
    const hasProduct=(groups:w.CandidateGroup[],ref:{product_id:string;product_version:number})=>
      groups.some(g=>g.items.some(c=>c.share_classes.some(s=>s.product_id===ref.product_id&&s.product_version===ref.product_version)));
    const apply=async()=>{
      // 规划资金只在模型真的改了它时才写入表单；与本人最近写回的值相同则保留表单上本人可能尚未保存的输入。
      if(cmd.cash_field&&cmd.cash_yuan){
        const field=cmd.cash_field==='invest'?'investment':cmd.cash_field;
        const saved=savedCash.current;
        if(!saved||saved.field!==field||saved.text!==cmd.cash_yuan)setCashDraft({field,text:cmd.cash_yuan});
      }
      if(cmd.kind==='planning'){
        setWorkflow('planning');
        // 已经在卡上的候选池（含“换一批”后的候选）原样保留，只改勾选；第一次打开时才生成规划方案。
        let groups=groupsRef.current.length&&baselineRef.current?groupsRef.current:null;
        if(!groups){
          const response=await run('plan_portfolio',{});
          if(response?.status!=='ok')return;
          groups=readPortfolioPlan(response.data,contextId).candidate_groups;
        }
        const planningRefs=agentSelection??cmd.products;
        for(const ref of planningRefs){
          if(hasProduct(groups,ref))continue;
          const match=await run('recommend_products',{filter:{mode:'name',name_query:ref.product_id}});
          const found=match?.status==='ok'?readCandidateGroup(match.data).items.find(c=>c.share_classes.some(s=>s.product_id===ref.product_id&&s.product_version===ref.product_version)):undefined;
          if(found)groups=groups.map(g=>g.bucket===found.bucket?{...g,items:[...g.items,found]}:g);
        }
        setCandidateGroups(groups);
        setCandidateSelection(selectRefs(emptyProductSelection(contextId),groups.flatMap(g=>g.items),planningRefs));
        return;
      }
      if(cmd.kind==='recommend'||cmd.kind==='purchase'){
        setWorkflow('target');
        const nextMode=cmd.name_query||cmd.products.length?'name':'category';
        // 检索条件没变时保留卡上已有的候选（含“换一批”后的候选），只改勾选。
        const sameSearch=groupsRef.current.length>0&&filterRef.current.category===(cmd.category??'')
          &&filterRef.current.nameQuery===(cmd.name_query??'');
        let groups:w.CandidateGroup[]=sameSearch?groupsRef.current:[];
        if(!sameSearch){
          setMode(nextMode);setNameQuery(cmd.name_query??'');setCategory(cmd.category??'');
          if(cmd.name_query){
            const response=await run('recommend_products',{filter:{mode:'name',name_query:cmd.name_query}});
            if(response?.status==='ok')groups=[readCandidateGroup(response.data)];
          }else if(cmd.category){
            const response=await run('recommend_products',{filter:{mode:'category',category:cmd.category}});
            if(response?.status==='ok')groups=[readCandidateGroup(response.data)];
          }
        }
        const requested=agentSelection??cmd.products;
        for(const p of requested){
          if(hasProduct(groups,p))continue;
          const response=await run('recommend_products',{filter:{mode:'name',name_query:p.product_id}});
          if(response?.status==='ok')groups=[...groups,readCandidateGroup(response.data)];
        }
        setCandidateGroups(groups);
        setCandidateSelection(selectRefs(emptyProductSelection(contextId),groups.flatMap(g=>g.items),requested));
        return;
      }
      if(cmd.kind==='positions'||cmd.kind==='redeem'){
        const response=await run('list_positions',{page:1,page_size:100});
        if(cmd.kind==='redeem'&&response?.status==='ok'){
          const rows=(response.data as Page).table_data.rows as w.PositionRow[];
          const selected=cmd.products.length?rows.filter(r=>cmd.products.some(p=>p.product_id===r.product_id&&p.product_version===r.product_version)):[];
          if(selected.length)setPositionState(current=>({...current,selected:selected.map(r=>r.position_key)}));  // 只勾选，由本人点“继续”进入填写
        }
        return;
      }
      if(cmd.kind==='returns')return;
      if(cmd.kind==='detail'&&cmd.products.length){setDetailView({id:cmd.products[0].product_id,version:cmd.products[0].product_version});return;}
      if(cmd.kind==='compare'){setCompareView(true);}
    };
    void apply().catch(e=>setError(wealthRequestFailure(e)));
  },[ready,reading,agentVisible,agentCommand,agentTaskId,agentRequestId,run,contextId]);
  const loadDetail=useCallback<ProductDetailLoader>(async(id,period,version)=>{
    const response=await run('show_product_detail',{product_id:id,product_version:version,period});
    if(response?.status!=='ok')throw new Error(response?.message??'详情查询失败');
    return response.data as ProductDetailData;
  },[run]);
  const loadComparison=useCallback<ComparisonLoader>(async ids=>{
    const refs=ids.map(id=>ready?.products.find(p=>p.product_id===id)).filter((p):p is w.Product=>!!p);
    if(refs.length!==ids.length)throw new Error('产品范围已变化');
    const response=await run('compare_products',{product_ids:ids},{object_type:'products',ids:refs.map(p=>`${p.product_id}:${p.version}`)});
    if(response?.status!=='ok')throw new Error(response?.message??'比较查询失败');
    return comparisonRows(response.data as w.Product[]);
  },[run,ready]);
  const recommend=(filter:Record<string,string>)=>void run('recommend_products',{filter});
  const match=()=>{if(serverForm){change(mode==='name'?{name_query:nameQuery.trim()}:{category});return;}recommend(mode==='name'?{mode:'name',name_query:nameQuery.trim()}:{mode:'category',category});};
  const changeWorkflow=(next:'planning'|'target')=>{
    if(workflow===next)return;
    setWorkflow(next);setPortfolio(null);setPlanningBaseline(null);setSelectionAttempted(false);setRatios(null);setCandidateGroups([]);
    setCandidateSelection({scopeKey:contextId,items:[],preferredShares:{}});setReviewing(false);
    setResults(current=>{const next={...current};delete next.planning;return next;});
    setActionErrors(current=>({...current,planning:''}));
  };
  const list=()=>void run('list_positions',{page:1,page_size:5});
  // 聊天任务卡：“勾选持仓”这一步完成后，才为已勾选的持仓展开“填写赎回数量”；回到勾选步骤时收起。
  const holdingsDone=!!agentCommand&&!!steps?.completed.includes('holdings');
  useEffect(()=>{
    if(!agentCommand)return;
    const result=results.positions;
    if(result?.status!=='ok'||result.action!=='list_positions'){setRedemptionRows(null);return;}
    const rows=(result.data as Page).table_data.rows as w.PositionRow[];
    setRedemptionRows(holdingsDone?rows.filter(row=>positionState.selected.includes(row.position_key)):null);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  },[holdingsDone,positionState.selected,results.positions]);
  const selectRedeem=(rows:w.PositionRow[])=>{
    setManualRedemptionInputs(undefined);
    setPositionState(current=>({...current,selected:rows.map(row=>row.position_key)}));setValue('');
    const result=results.positions;
    const allRows=result?.status==='ok'&&result.action==='list_positions'?(result.data as Page).table_data.rows as w.PositionRow[]:rows;
    if(onView)onView(holdingsSelection(allRows,rows.map(row=>row.position_key)));
    setRedemptionRows(rows);
  };
  const appliedHandoff = useRef<ManualPrefill>();
  useEffect(() => {
    if (agentCommand || !ready || reading || !manualHandoff || appliedHandoff.current === manualHandoff) return;
    appliedHandoff.current = manualHandoff;
    const task = manualHandoff.task as Partial<NovaWealthCard>;
    const command = task.command;
    const view = task.view_context;
    if (task.context_id && task.context_id !== contextId) {
      setActivityNotice('理财账户范围已变化，请核对账户后重试。');
      return;
    }
    if (command?.kind === 'positions' || command?.kind === 'redeem' || command?.kind === 'returns' || command?.kind === 'assets') {
      setBrowseTab('holdings');
      if (command.kind === 'returns') setManualPeriod(command.period);
      if (command.kind === 'positions' || command.kind === 'redeem') {
        const page = task.form?.positions_page as Page | undefined;
        const selected = (view?.selected_products ?? []).flatMap(item=>item.position_key?[item.position_key]:[]);
        setManualRedemptionInputs(view?.redemption_inputs);
        setRedemptionRows(null);
        if (page?.table_data?.scope_key) {
          const rows = page.table_data.rows as w.PositionRow[];
          setResults(current=>({...current,positions:{schema_version:'wealth-action-result-v1',request_id:task.request_id??'',
            context_id:contextId,session_id:'',session_version:0,action:'list_positions',status:'ok',
            message:'',data:page,required_fields:[],allowed_actions:[]}}));
          setPositionState(current=>({...current,scope:JSON.stringify([userId,contextId,page.table_data.scope_key]),selected}));
          const selectedRows = rows.filter(row=>selected.includes(row.position_key));
          if (!task.execution_plan_id && selectedRows.length && selectedRows.length===selected.length &&
              (view?.completed_stages?.includes('holdings') || Object.keys(view?.redemption_inputs??{}).length)) {
            setRedemptionRows(selectedRows);
            return;
          }
        } else if(!task.execution_plan_id) list();
      }
    } else if (command?.kind === 'detail' || command?.kind === 'compare') {
      setBrowseTab('products');
      if (command.kind === 'compare') {
        setHandoffComparison(command.products);
        setCompareView(true);
      }
      else if (command.products.length) {
        const product = command.products[0];
        setResearchId(product.product_id);
        setDetailView({ id: product.product_id, version: product.product_version,
          period: view?.chart_period });
      }
    } else {
      setBrowseTab(null);
      if (command?.kind === 'planning' || command?.kind === 'recommend' || command?.kind === 'purchase') {
        setWorkflow(command.kind==='planning'?'planning':'target');
        if (view?.search_mode || view?.name_query || command.name_query) setMode(view?.search_mode??'name');
        else if (view?.search_category || command.category) setMode('category');
        if (view?.name_query !== undefined || command.name_query != null) setNameQuery(view?.name_query??command.name_query??'');
        if (view?.search_category !== undefined || command.category != null) setCategory(view?.search_category??command.category??'');
        if (view?.cash_yuan != null || command.cash_yuan != null) {
          const field=command.cash_field==='invest'?'investment':command.cash_field;
          setCashDraft({field:view?.cash_field??field??'reserve',text:view?.cash_yuan??command.cash_yuan??''});
        }
        const form=task.form;
        if (form) {
          try {
            const groups=(form.candidate_groups??[]).map(readCandidateGroup);
            const kept=form.selected_families?.length
              ? readCandidateGroup({status:'ok',bucket:null,filter:{mode:'general'},items:form.selected_families}).items : [];
            const baseline=form.baseline?readPortfolioPlan(form.baseline,contextId):null;
            const plan=form.portfolio?readPortfolioPlan(form.portfolio,contextId):null;
            setCandidateGroups(groups);
            setCandidateSelection(selectRefs(emptyProductSelection(contextId),[...groups.flatMap(group=>group.items),...kept],
              view?.selected_products??command.products??[]));
            setPlanningBaseline(baseline);
            setPortfolio(plan);
            setReviewing(!!plan);
          } catch (reason) {
            setActivityNotice(wealthRequestFailure(reason));
          }
        }
      }
    }
    if (!task.execution_plan_id && command?.kind !== 'assessment' && command?.kind !== 'detail' && command?.kind !== 'compare') {
      setManualFocus(value => value + 1);
    }
  }, [agentCommand, ready, reading, manualHandoff]);

  useEffect(() => {
    if (!manualFocus) return;
    const panel = document.getElementById(wealthPanelId(workspaceTab));
    const command = manualHandoff?.task.command as NovaWealthCommand | undefined;
    focusWorkspaceTarget(command?.kind==='returns' ? returnsRef.current : panel);
    setManualFocus(0);
  }, [manualFocus, workspaceTab]);

  const openReturns=()=>{focusWorkspaceTarget(returnsRef.current);};
  const returnsSource=useMemo<ReturnsPreviewSource>(()=>({actualBank:true,scenarios:[],notice:'',defaultDate:'',scenarioNotice:()=>'',
    load:async query=>{const result=await w.get<WealthReturns>('/returns?'+new URLSearchParams(Object.entries(query).filter(([,v])=>v!==undefined).map(([k,v])=>[k,String(v)])).toString());
      if(result.asset_scope_id!==ready?.assets.asset_summary?.asset_scope_id)throw new Error('授权资产范围已变化');return result;}
  }),[ready]);
  const reviewPlanning=async()=>{
    if(executionActive||busy||planningReviewLock.current)return;
    setSelectionAttempted(true);
    if(!cashBudget||poolHint.warning){fail('planning',poolHint.warning||'请先填写有效的规划资金。');return;}
    if(serverForm){
      planningReviewLock.current=true;
      setPlanningReviewPending(true);
      setActionErrors(current=>({...current,planning:''}));
      try{
        const message=await onCardChange!({...budgetChange(cashDraft),advance:'next_step'});
        if(message)fail('planning',message);
      }
      finally{planningReviewLock.current=false;setPlanningReviewPending(false);}
      return;
    }
    const selected=candidateSelection.items.map(({share})=>({product_id:share.product_id,product_version:share.product_version,share_class:share.share_class}));
    await run('plan_portfolio',{selected,cash_reserve_fen:cashBudget.reserve,available_cash_fen:availableCash});
  };
  useStepInstruction('budget',()=>{if(!serverForm)return reviewPlanning();});
  const autoPlanAttempted=useRef(false);
  useEffect(()=>{
    // 服务端表单模式下配置方案只在本人或模型明确推进时由服务端生成，这里不再自动生成。
    if(serverForm||!agentCommand||(!agentCommand.auto_prepare&&!steps?.completed.includes('budget'))||agentCommand.kind!=='planning'||autoPlanAttempted.current||reviewing||busy||!cashBudget||!planningBaseline||poolHint.warning)return;
    autoPlanAttempted.current=true;
    const selected=candidateSelection.items.map(({share})=>({product_id:share.product_id,product_version:share.product_version,share_class:share.share_class}));
    void run('plan_portfolio',{selected,cash_reserve_fen:cashBudget.reserve,available_cash_fen:availableCash}).then(result=>{
      if(result?.status==='ok')steps?.complete('cash_management','stable','growth','selected','budget');
    });
  },[agentCommand,reviewing,busy,cashBudget,planningBaseline,poolHint.warning,candidateSelection,run]);
  const picking=useStepVisible(PICKING_STAGES);
  const renderResult=(slot:ResultSlot)=>{
    if(slot==='redemption'&&(redemptionRows||confirm))return null;
    const result=results[slot];
    const selectionWarning=slot==='planning'&&workflow==='planning'&&selectionAttempted?poolHint.warning:'';
    const actionError=slot==='planning'&&serverForm&&steps?.active==='budget'?undefined:selectionWarning||actionErrors[slot];
    if(!result&&pending!==slot&&!actionError)return null;
    // 选品结果只在选品步骤页显示；错误和进行中的请求在任何一页都要看到。
    if(slot==='planning'&&!picking&&!actionError&&pending!==slot)return null;
    const candidatePage=result?.status==='ok'&&result.action==='list_positions'?result.data as Page:null;
    const page=ready&&candidatePage?.table_data.scope_key===ready.assets.asset_summary?.asset_scope_id?candidatePage:null;
    const compared=result?.status==='ok'&&result.action==='compare_products'?result.data as w.Product[]:null;
    const converted=result?.status==='ok'&&result.action==='preview_redemption'?result.data as Converted:null;
    const detail=result?.status==='ok'&&result.action==='show_product_detail'?result.data as ProductDetailData:null;

    return <section className="action-result" aria-label={resultTitles[slot]} aria-live="polite" aria-busy={pending===slot}><h3>{resultTitles[slot]}</h3>{pending===slot&&<p role="status">正在查询 / 核对…</p>}{actionError&&<p role="alert" className="action-error">{wealthFeedback(actionError)}</p>}{result&&<><p className="action-result-message">{wealthFeedback(result.message)}</p>{(pending===slot||actionErrors[slot])&&<p className="consumer-note">下方保留上次结果，请以本次完成后的反馈为准。</p>}{result.status==='blocked'&&<p className="consumer-note">本次操作未执行；可继续查询本人持仓与收益，操作限制见上述原因。</p>}
      {result.required_fields.map(field=><div key={field.field}><p>{field.reason}</p>{field.options&&field.options.length>0&&<label>补充选择<select defaultValue="" onChange={e=>{if(field.field==='redemption.position_key'){setPositionState(current=>({...current,selected:[e.target.value]}));}else if(field.field==='product_id'){setTarget(e.target.value);}}}><option value="">请选择</option>{field.options.map(x=><option value={x.id} key={x.id}>{x.label}</option>)}</select></label>}</div>)}
      {page&&page.table_data.object_type==='positions'&&<AgentStepCard stage="holdings" title="勾选要赎回的持仓" canContinue={positionState.selected.length>0}><PositionTable stepped={!!agentCommand} data={{...page.table_data,scope_key:JSON.stringify([userId,contextId,page.table_data.scope_key])}} control={{state:positionState,onChange:next=>{setPositionState(next);if(redeemForm){if(next.selected.join('|')!==positionState.selected.join('|'))holdingsChange(next);}else if(onView)onView(holdingsSelection(page.table_data.rows as w.PositionRow[],next.selected));}}} loadDetail={loadDetail} blockedAccounts={blockedAccounts} onRedeem={agentCommand?undefined:selectRedeem} onReturns={agentCommand?undefined:openReturns}/></AgentStepCard>}
      {converted&&<><p>赎回{converted.resolved_units}份 · 比例{(Number(converted.holding_ratio)*100).toFixed(4)}% · 市值{w.money(converted.estimated_market_value_fen)}</p><p>预计费用{w.money(converted.estimated_fee_fen)} · 预计到账{w.money(converted.estimated_net_cash_fen)}</p><button onClick={()=>setConfirm(converted)}>继续本人确认与验证</button></>}
      {detail&&<article><h4>{detail.name} · {detail.product_id}</h4><p>风险等级 {detail.risk_level??'尚未核实'} · 最新净值 {detail.latest_nav?.nav??'缺少资料'}（{detail.latest_nav?.date??'未知'}）</p><p>{detail.chart?.notice??'暂无行情'} · 已读取{detail.chart?.points.length??0}个行情点。可继续打开下方完整详情查看图表。</p><details><summary>起购、持有与到账规则</summary><p>起购 {w.money(detail.rules?.min_amount_fen)} · 持有期 {detail.rules?.holding_days??'未核实'}天 · 赎回成交后即时到账</p><p>资料时点（北京时间）：{beijingTime(detail.as_of)}</p></details><button className="secondary" onClick={()=>setDetailView({id:detail.product_id,version:detail.product_version})}>打开完整产品详情</button></article>}
      {compared&&<><p>已比较{compared.length}只产品：{compared.map(p=>p.name).join('、')}。</p><button className="secondary" onClick={()=>setCompareView(true)}>重新选择并查看比较</button></>}
    </>}</section>;
  };
  return <section aria-label={agentCommand ? '理财任务' : '理财工作台'} className={'structured-actions ' + (agentCommand ? 'nova-wealth-actions' : 'wealth-workspace')}>
    {agentCommand ? <h2>理财任务</h2> : <div className="wealth-tabs-row workspace-tab-bar">
      <WorkspaceTabs id="wealth" label="理财" items={wealthTabs} value={workspaceTab} panelId={wealthPanelId}
        isDisabled={tab => isPurchaseTab(tab) && tab !== workflow && (!ready || busy || executionActive)}
        onChange={tab => {
          if (tab === 'holdings' || tab === 'products') {
            setBrowseTab(tab);
          } else {
            changeWorkflow(tab);
            setBrowseTab(null);
          }
        }} />
      <div className="wealth-tabs-actions">
        <span className="wealth-refresh-status" role="status">{reading&&ready?'正在刷新账户资料…':''}</span>
        {workspaceActions}
      </div>
    </div>}
    {!ready && reading && <p role="status">正在读取账户资料…</p>}
    {error && <div className="wealth-load-error"><p role="alert">{wealthFeedback(error)}</p><button type="button" className="secondary" onClick={() => setReload(n => n + 1)}>重试</button></div>}{activityNotice&&<p role="status" className="consumer-warning">{activityNotice}</p>}{agentCommand?.kind==='assets'&&ready&&<section aria-label="本人理财资产"><p>当前可用现金 {w.money(availableCash)} · 持仓市值 {w.money(currentHoldings)}{ready.assets.receivable_fen>0&&<> · 历史赎回应收 {w.money(ready.assets.receivable_fen)}</>}</p><p>总资产 {w.money(ready.assets.asset_summary?.total_assets_fen)}</p></section>}{agentCommand&&reading&&ready&&<p role="status">正在刷新账户资料…</p>}{blockedAccounts.length>0&&<p className="consumer-warning">账户 {Array.from(new Set(blockedAccounts)).join('、')} 存在人工接管或暂停任务。资料可继续查询；相关交易仍受银行权限检查。</p>}
    <div role={agentCommand ? undefined : 'tabpanel'} id={agentCommand ? undefined : 'wealth-panel-purchase'}
      aria-labelledby={agentCommand ? undefined : 'wealth-tab-' + workflow} tabIndex={agentCommand ? undefined : -1}
      hidden={!agentCommand && !isPurchaseTab(workspaceTab)}>
    <fieldset hidden={!!agentCommand&&!['planning','recommend','purchase'].includes(agentCommand.kind)} disabled={busy||!ready}><legend>{agentCommand ? '规划与推荐' : workflow === 'planning' ? '规划设置' : '匹配产品'}</legend>
      <AgentStepCard stage="match" onAdvance={()=>{if(executionActive||busy)return;if(workflow==='planning'){if(serverForm)change({});else void run('plan_portfolio',{});}else if(mode==='name'?nameQuery.trim():category)match();}} title={workflow==='planning'?'规划设置':'产品匹配'}>{agentCommand&&onSwitchWorkflow&&workflow==='planning'&&<p className="consumer-note">当前为整体理财规划。<button type="button" className="secondary" disabled={executionActive||busy} onClick={()=>onSwitchWorkflow('recommend')}>改为目标产品推荐</button></p>}
      {workflow==='planning'?<>{!(serverForm&&planningBaseline)&&<button disabled={executionActive} onClick={()=>{if(serverForm)change({});else void run('plan_portfolio',{});}}>生成理财规划</button>}</>:<>
        <div className="wealth-match-fields">
        <label>匹配方式<select aria-label="匹配方式" value={mode==='name'?'name':'category'} onChange={e=>{if(serverForm)change({search_mode:e.target.value});else setMode(e.target.value);}}>{searchModes.map(choice=><option key={choice.value} value={choice.value}>{choice.label}</option>)}</select></label>
        {mode==='name'?<label>产品名称或代码<input aria-label="推荐产品名称或代码" value={nameQuery} onChange={e=>setNameQuery(e.target.value)}/></label>:<label>产品类别<select aria-label="产品类别" value={category} onChange={e=>{if(serverForm)change({category:e.target.value});else setCategory(e.target.value);}}>{agentCommand&&!category&&<option value="" disabled>请选择产品类别</option>}{categories.map(choice=><option key={choice.value} value={choice.value}>{choice.label}</option>)}</select></label>}
        </div>
        <button disabled={mode==='name'?!nameQuery.trim():!category} onClick={match}>匹配产品</button>
      </>}
      </AgentStepCard>{pending==='planning'&&<p role="status">{workflow==='planning'?'正在计算整体配置…':'正在匹配产品…'}，请等待当前请求完成。</p>}{renderResult('planning')}
      {candidateGroups.length>0&&ready&&<><ProductPicker requiredBuckets={workflow==='planning'?poolHint.required:undefined} selectionLocked={executionActive} allowEmptySelection={workflow==='planning'&&!!planningBaseline&&poolHint.required.length===0} selectionDescription={workflow==='planning'?poolHint.description:undefined} planningRefresh={workflow==='planning'} continueDisabled={workflow==='planning'&&(!cashBudget||!planningBaseline)} beforeContinue={<><PlanningCashInput disabled={executionActive||planningReviewPending} holdings={currentHoldings} available={availableCash} draft={cashDraft} onChange={cashChange} onFocus={()=>{cashEdit.current.focused=true;}} onBlur={cashBlur}/>{planningReviewPending&&<p role="status">正在核对所选产品和规划资金…</p>}{serverForm&&selectionAttempted&&(poolHint.warning||actionErrors.planning)&&<p role="alert">{wealthFeedback(poolHint.warning||actionErrors.planning||'')}</p>}</>} showBuckets={workflow==='planning'} groups={candidateGroups} scopeKey={ready.assets.context_id??'legacy-v1'} selection={candidateSelection} onSelectionChange={selectionChange} busy={busy||planningReviewPending||savingSelection}
        onRefreshGroup={(group,ids)=>serverForm?change({advance:'next_batch',...(workflow==='planning'&&group.bucket?{batch_bucket:group.bucket}:{})}):void run('recommend_products',{filter:group.filter,cursor:group.next_cursor,selected_family_ids:workflow==='planning'?[...ids,...group.items.map(i=>i.family_id)]:ids,selected:workflow==='planning'?candidateSelection.items.map(({share})=>({product_id:share.product_id,product_version:share.product_version,share_class:share.share_class})):undefined})}
        loadDetail={loadDetail} loadComparison={loadComparison} onContinue={workflow==='planning'?reviewPlanning:undefined}/>{workflow==='target'&&<TargetPurchase initialAmountsKey={agentRequestId??(manualPurchase?manualHandoff?.key:undefined)} novaTaskId={agentTaskId} initialAmounts={serverForm?agentCard?.view_context?.amounts_yuan??{}:agentCommand?Object.fromEntries(agentCommand.products.map((p,i)=>[p.product_id,agentCommand.amounts_yuan[i]??''])):manualAmounts} onPrepared={onPrepared} selection={candidateSelection} assets={ready.assets} accountId={ready.accountId} onActivity={onActivity}/>}</>}
      {workflow==='planning'&&portfolio&&(reviewing||executionActive)&&<StructuredPortfolioReview onPrepared={onPrepared} onFlowActive={setExecutionActive} key={`${portfolio.portfolio_id}:${portfolio.snapshot_id}`} plan={portfolio} selection={candidateSelection} ratios={ratios} onRatiosChange={setRatios} onActivity={()=>{setActivityNotice('银行操作已返回，资金与持仓已刷新；请以银行实际结果为准。');onActivity();}}
        onRevise={async selection=>{const result=await run('revise_portfolio',{selection},{object_type:'products',ids:selection.items.map(i=>`${i.product_id}:${i.product_version}`)},true);if(result?.status!=='ok')throw new Error(result?.message??'比例调整未完成，请按当前范围检查输入后重试。');return readPortfolioPlan(result.data,portfolio.context_id??contextId);}}
        onPrepare={async (plan)=>{if(!ready?.assets.cash.some(a=>a.account_id===ready.accountId&&['savings','checking'].includes(a.account_type)))throw new Error('当前理财绑定的借记账户不可用，请刷新账户资料。');const paymentAccountId=ready.accountId;let result;
          try{result=await run('prepare_purchase',{portfolio_id:plan.portfolio_id,expected_version:plan.version,snapshot_id:plan.snapshot_id,...(paymentAccountId?{payment_account_id:paymentAccountId}:{})},undefined,true);}
          catch(e){
            // 方案生成后银行资料（如产品净值）有更新，原方案永久失效，再点同一方案只会反复失败。
            // 按相同的已选产品和规划资金重新生成方案，交给本人重新核对配置；不会自动准备预览或下单。
            if(!STALE_PLAN_FACTS.includes((e as {code?:string}).code??'')||!cashBudget)throw e;
            if(serverForm){const error=await onCardChange!({advance:'next_step'});if(error)throw new Error(error);const notice='生成方案后银行资料（如产品净值）有更新，原方案已失效。已按最新数据重新生成方案，请重新核对上方配置后再继续；尚未下单或占款。';setActivityNotice(notice);throw new Error(notice);}
            const selected=candidateSelection.items.map(({share})=>({product_id:share.product_id,product_version:share.product_version,share_class:share.share_class}));
            const regenerated=await run('plan_portfolio',{selected,cash_reserve_fen:cashBudget.reserve,available_cash_fen:availableCash},undefined,true);
            if(regenerated?.status!=='ok')throw e;
            const notice='生成方案后银行资料（如产品净值）有更新，原方案已失效。已按最新数据和相同的已选产品、规划资金重新生成方案，请重新核对上方配置后再点“核对差额与准备预览”；尚未下单或占款。';
            setActivityNotice(notice);throw new Error(notice);
          }if(result?.status!=='ok')throw new Error(result?.message??'差额准备未完成，请重新核对。');setActivityNotice('');return result.data as w.PreparedPortfolio;}}/>}
    </fieldset>
    </div>
    <div role={agentCommand ? undefined : 'tabpanel'} id={agentCommand ? undefined : 'wealth-panel-holdings'}
      aria-labelledby={agentCommand ? undefined : 'wealth-tab-holdings'} tabIndex={agentCommand ? undefined : -1}
      hidden={!agentCommand && workspaceTab !== 'holdings'}>
    <fieldset hidden={!!agentCommand&&!['positions','redeem'].includes(agentCommand.kind)} disabled={busy||!ready}><legend>持仓查询</legend><button onClick={()=>list()}>查询我的持仓</button>{renderResult('positions')}</fieldset>
    <fieldset aria-label="整体理财收益" hidden={!!agentCommand&&agentCommand.kind!=='returns'} ref={returnsRef} disabled={reading||!ready}>
      {ready&&(!agentCommand||agentCommand.kind==='returns')&&<ReturnsView key={JSON.stringify([userId,ready.assets.asset_summary?.asset_scope_id,agentCommand?'nova':manualPeriod])} source={returnsSource} initialPeriod={agentCommand?.kind === 'returns' ? agentCommand.period : manualPeriod} onPeriodChange={displayForm?period=>change({period}):undefined}/>}
    </fieldset>
    </div>
    {!agentCommand && <div role="tabpanel" id="wealth-panel-products" aria-labelledby="wealth-tab-products"
      tabIndex={-1} hidden={workspaceTab !== 'products'}>
      <fieldset disabled={!ready || busy}>
        <legend>产品资料</legend>
        <label>产品<select aria-label="产品" value={researchId} onChange={event => setResearchId(event.target.value)}>
          <option value="">选择产品</option>
          {ready?.products.map(product => <option key={product.product_id} value={product.product_id}>{product.name} · {product.product_id}</option>)}
        </select></label>
        <div className="confirm">
          <button type="button" disabled={!ready?.products.some(product => product.product_id === researchId)} onClick={() => {
            const product = ready?.products.find(item => item.product_id === researchId);
            if (product) setDetailView({ id: product.product_id, version: product.version });
          }}>查看产品详情</button>
          <button type="button" className="secondary" disabled={(ready?.products.length ?? 0) < 2} onClick={() => { setHandoffComparison(undefined); setCompareView(true); }}>比较产品</button>
        </div>
      </fieldset>
    </div>}
    {/* 聊天中的产品详情卡：卡片要展示的产品资料与净值图内联在卡内，不弹出浮层，也不能关掉。 */}
    {agentVisible&&ready&&!reading&&agentCommand?.kind==='detail'&&agentCommand.products[0]&&<ProductDetail inline productId={agentCommand.products[0].product_id} productVersion={agentCommand.products[0].product_version} onClose={()=>{}}
      chartPeriod={agentCard?.view_context?.chart_period??'1y'} onChartPeriod={displayForm?period=>change({chart_period:period}):undefined}/>}
    {detailView&&!(agentCommand?.kind==='detail'&&agentCommand.products[0]?.product_id===detailView.id&&agentCommand.products[0]?.product_version===detailView.version)&&<ProductDetail productId={detailView.id} productVersion={detailView.version} loadDetail={loadDetail} onClose={()=>setDetailView(null)}
      chartPeriod={displayForm?agentCard?.view_context?.chart_period??'1y':detailView.period} onChartPeriod={displayForm?period=>change({chart_period:period}):undefined}/>}
    {compareView&&ready&&<ProductComparison products={agentCommand?.kind==='compare'&&agentCommand.products.length>=2?agentCommand.products:handoffComparison?.length?handoffComparison:candidateSelection.items.length>=2&&candidateSelection.items.length<=4?candidateSelection.items.map(r=>({product_id:r.share.product_id,name:r.candidate.name})):ready.products} loadComparison={loadComparison} onClose={()=>setCompareView(false)}/>}
    {confirm&&<SingleTradePreview preview={confirm.preview} redemption={confirm} onClose={()=>setConfirm(null)} onActivity={onActivity} onCompleted={setActivityNotice}/>}
    {redemptionRows&&<RedemptionDialog serverInputs={redeemForm?agentCard?.view_context?.redemption_inputs??{}:undefined}
      initialInputs={manualRedemptionInputs}
      onInputCommit={redeemForm?(key,input)=>change({holdings:[{position_key:key,input_mode:input.mode,value:input.value||null}]}):undefined}
      novaTaskId={agentTaskId} inline={!!agentCommand} onPrepared={onPrepared} initialInput={agentCommand?.redemption_value?{mode:agentCommand.redemption_input,value:agentCommand.redemption_value,redemption:agentCommand.redemption_mode}:undefined} rows={redemptionRows} contextId={contextId} fixtureOnly={false} blockedAccounts={blockedAccounts} onClose={()=>setRedemptionRows(null)} onCompleted={message=>{setActivityNotice(message);setRedemptionRows(null);}} onActivity={onActivity}/>}
  </section>;
}
