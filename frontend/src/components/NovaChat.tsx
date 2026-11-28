import { ToolbarIcon, useToolbarPopup } from './ToolbarControls';
import {showNovaMessage} from './novaMessageVisibility';
import {requestFeedback} from '../utils/requestFeedback';
import {NovaTaskSlot,useNovaPresentation,type TaskMeta} from './NovaTaskPresentation';
import {apiClient} from '../services/api';
import './Wealth/novaWealth.css';
import NovaVoiceInput from './NovaVoiceInput';
import NovaComposerFeedback from './NovaComposerFeedback';
import {useNovaSpeech} from './useNovaSpeech';
import { NovaMascotTarget as NovaMascot, type NovaMascotState } from './NovaMascot';
import {appendVoiceText, NOVA_MAX_INPUT} from '../utils/voiceInput';
import {getNovaExecutionQueue,advanceNovaExecutionQueue,stopNovaExecutionQueue,type NovaExecutionQueue} from '../services/nova';
import {createPortal} from 'react-dom';
import {getNovaWealthCards,deleteNovaConversation,deleteAllNovaConversations,type NovaWealthCard as WealthCard} from '../services/nova';
import { FormEvent, type ComponentProps, type ComponentPropsWithoutRef, type MutableRefObject, type RefObject, useEffect, useLayoutEffect, useRef, useState, lazy, Suspense } from 'react';
import NovaTransferCard from './NovaTransferCard';
import NovaCollectionCard from './NovaCollectionCard';
import NovaCardOperationCard from './NovaCardOperationCard';
import NovaSubscriptionCancelCard from './NovaSubscriptionCancelCard';
import NovaContactCard from './NovaContactCard';
import NovaCalendarCard from './NovaCalendarCard';
import NovaShopCard from './NovaShopCard';
import NovaScheduledTaskCard from './NovaScheduledTaskCard';
import NovaPaymentRequestCard from './NovaPaymentRequestCard';
import NovaBillCard from './NovaBillCard';
import {getNovaBillResults,getNovaWealthViews,type NovaWealthProductView,getNovaTaskGraphs,type NovaBillResult,type BillResultTarget,type NovaTaskGraph as TaskGraph} from '../services/nova';
import NovaTaskGraph from './NovaTaskGraph';
import NovaTurnAudit from './NovaTurnAudit';
import ContentBoundary from './ContentBoundary';
import { getNovaBillActions, type NovaBillAction, type NovaPromptRequest } from '../services/nova';
import { formatYuanText } from '../utils/money';
import { streamNova, continueNovaTaskSpace, getNovaVoiceReply, getNovaTaskSession, listNovaConversations, createNovaConversation, getNovaConversation, NovaConversation, NovaMessage, NovaReply, NovaPageContext, NovaStreamEvent, NovaTransferTask, NovaTaskRequest, NovaTaskSession, NovaCollectionCard as CollectionCard, NovaChatCardTask, NovaChatSubscriptionTask, NovaChatCalendarTask, NovaChatShopTask, NovaChatScheduledTask, NovaPaymentRequestTask, NovaChatContactTask } from '../services/nova';
import {useNovaBillState,useNovaTaskState,useNovaWealthState,useNovaQueueState,useNovaPresentationState,
  businessRequestContext,prepareNovaBusinessTurn,
  type NovaCompletedTurn,type NovaFailedTurn} from './useNovaBusinessStates';

const MarkdownReply = lazy(() => import('./NovaMarkdown'));
const NovaBillResults=lazy(()=>import('./NovaBillResults'));
const NovaWealthProductView=lazy(()=>import('./NovaWealthProductView'));
const NovaWealthCard=lazy(()=>import('./NovaWealthCard'));

function NovaMarkdown(props: ComponentProps<typeof MarkdownReply>) {
  return <ContentBoundary fallback={<p className="nova-plain-reply">{props.content}</p>}>
    <Suspense fallback={<p aria-busy="true">正在呈现回复…</p>}>
      <MarkdownReply {...props}/>
    </Suspense>
  </ContentBoundary>;
}

type Entry = NovaMessage & { details?: NovaReply; streaming?: boolean; status?: string };
const VOICE_PROMPT = '按住麦克风/空格语音输入，松开发送';

// Red and green bend the backdrop horizontally and vertically near the glass edges.
const COMPOSER_REFRACTION_MAP = `data:image/svg+xml,${encodeURIComponent(`
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" preserveAspectRatio="none">
    <defs>
      <linearGradient id="x">
        <stop offset="0" stop-color="#fa0080"/><stop offset=".04" stop-color="#800080"/>
        <stop offset=".96" stop-color="#800080"/><stop offset="1" stop-color="#060080"/>
      </linearGradient>
      <linearGradient id="y" x2="0" y2="1">
        <stop offset="0" stop-color="#00fa00"/><stop offset=".23" stop-color="#008000"/>
        <stop offset=".77" stop-color="#008000"/><stop offset="1" stop-color="#000600"/>
      </linearGradient>
    </defs>
    <rect width="100" height="100" fill="url(#x)"/>
    <rect width="100" height="100" fill="url(#y)" style="mix-blend-mode:screen"/>
  </svg>`)}`;

function ComposerInput({ inputRef, followTranscript, ...props }: ComponentPropsWithoutRef<'input'> & {
  inputRef: RefObject<HTMLInputElement>;
  followTranscript: boolean;
}) {
  useLayoutEffect(() => {
    const field = inputRef.current;
    if (followTranscript && field) field.scrollLeft = field.scrollWidth;
  }, [inputRef, followTranscript, props.value]);
  return <input ref={inputRef} {...props} />;
}
const TOOL_LABELS: Record<string, string> = {
  list_scheduled_tasks: '定时任务查询',
  describe_bank_capabilities: '业务能力介绍',
  list_cards: '卡片列表', get_card: '卡片详情', list_subscriptions: '订阅列表与预计月费', get_subscription: '订阅详情',
  get_financial_overview: '账户概览', verify_outgoing_transfer: '转账核验', get_bill_analysis: '账单分析', list_transactions: '流水列表',
  list_contacts: '联系人列表', search_contacts: '联系人搜索',
  get_transaction: '流水详情', list_calendar_events: '日程查询', search_calendar_events: '活动搜索', get_calendar_event: '活动详情',
  list_shop_products: '店铺商品', get_shop_product: '商品详情与报价', list_shop_orders: '本人店铺订单', get_shop_order: '订单付款状态',
  manage_task_card: '任务卡', list_card_transactions: '用卡记录', project_cashflow: '只读现金流情景', get_subscription_insights: '订阅扣费核对',
  list_payment_requests: '现有收款申请',
  search_wealth_products:'理财产品检索',get_wealth_product:'理财产品资料',compare_wealth_products:'理财产品比较',get_wealth_positions:'理财持仓',get_wealth_returns:'理财收益',get_wealth_assets:'理财资产概览',get_wealth_risk_assessment:'风险评估状态',
  get_bill_catalog: '商户、标签与分类规则', list_bill_anomalies: '账单异常核对',
  preview_bill_merchant_change: '商户变更预览',
  get_budget_status: '预算与预警', list_forecast_reviews: '预测复盘', list_recurring_records: '周期收支',
};
const VISIBLE_TOOL_NAMES = new Set(Object.keys(TOOL_LABELS).filter(name => name !== 'describe_bank_capabilities'));
const visibleToolCalls = (reply?: NovaReply) => reply?.tool_calls.filter(call => VISIBLE_TOOL_NAMES.has(call.name)) ?? [];
const money = (value: unknown) => typeof value === 'number' ? (value / 100).toLocaleString('zh-CN', { style: 'currency', currency: 'CNY' }) : '暂无';
function queryRecord(call: NovaReply['tool_calls'][number]): string {
  const result = call.result;
  if (result.error) return String(result.message || result.error);
  if (call.name === 'describe_bank_capabilities') {
    const catalog = result as { businesses?: unknown[] };
    return `当前已接入 ${catalog.businesses?.length ?? 0} 类业务`;
  }
  const data = result.data as { totals?: Record<string, unknown>; query?: { date?: string }; total?: number; page?: number; has_more?: boolean; tx_id?: string; counterparty?: string; amount_fen?: number } | undefined;
  if (call.name.includes('shop')) {
    const shop = result.data as { total?: number; order_id?: string; status?: string; requested_quantity?: number; estimated_total_fen?: number; product?: { name?: string; price_fen?: number } } | undefined;
    const labels: Record<string, string> = { PENDING_PAYMENT: '等待付款', COMPLETED: '交易完成', PAYMENT_CLOSED: '付款已关闭', REFUNDED: '已退款' };
    const fact = call.name === 'get_shop_product' ? `${shop?.product?.name} · 单价 ${money(shop?.product?.price_fen)} · ${shop?.requested_quantity}件报价 ${money(shop?.estimated_total_fen)}`
      : call.name === 'get_shop_order' ? `订单 · ${labels[shop?.status || ''] || '状态待核对'}` : `共 ${shop?.total ?? 0} 项匹配结果`;
    return `模拟店铺 · ${result.shop_name} · ${fact}`;
  }
  if (call.name.includes('calendar')) {
    const calendar = result.data as { total?: number; title?: string; keyword?: string; query?: { start?: string; end_exclusive?: string } } | undefined;
    const dateRange = calendar?.query ? `\n范围：${calendar.query.start} 至 ${calendar.query.end_exclusive}（不含终点）` : '';
    return `本人日历 · ${calendar?.title || calendar?.keyword || '日程查询'} · 共 ${calendar?.total ?? 0} 项${dateRange}\n时区：${result.timezone}`;
  }
  if (call.name === 'manage_task_card') {
    // 统一任务卡工具的回复由服务端按实际写入差异生成。
    const card = result as { reply?: string; message?: string; error?: string };
    return `模拟银行 · ${card.reply || card.message || '请核对任务卡'}`;
  }
  if (call.name === 'list_payment_requests') {
    const requests = result as { total?: number; matched_count?: number; message?: string };
    return `模拟银行 · ${requests.message || `找到 ${requests.total ?? requests.matched_count ?? 0} 笔收款申请`}`;
  }
  let text = '模拟银行数据';
  if (['list_cards', 'get_card', 'list_subscriptions', 'get_subscription'].includes(call.name)) {
    const item = result.data as { total?: number; card_number?: string; merchant_name?: string; status?: string; summary?: { monthly_commitment_fen?: number } };
    const labels:Record<string,string>={ACTIVE:'生效中',LOCKED:'已锁定',LOST:'已挂失',CANCELLED:'已取消',REPLACED:'已换卡'};
    text += call.name.startsWith('list_') ? ` · 共 ${item.total ?? 0} 项匹配结果` : ` · ${item.card_number || item.merchant_name} · ${labels[item.status??'']??'状态待核对'}`;
    if (item.summary) text += ` · 预计月费 ${money(item.summary.monthly_commitment_fen)}（非已扣款）`;
  }
  if (call.name === 'get_financial_overview') text += ` · 储蓄账户可用 ${money(data?.totals?.available_fen)} · 占款 ${money(data?.totals?.held_fen)}`;
  if (call.name === 'get_bill_analysis') text += ` · ${data?.query?.date} · 消费原额 ${money(data?.totals?.consumption_fen)}`;
  if (call.name === 'list_transactions') text += ` · ${data?.query?.date} · 共 ${data?.total} 笔 · 第 ${data?.page} 页${data?.has_more ? '，还有下一页' : ''}`;
  if (call.name === 'project_cashflow') {
    const projection = result.data as { days?: number; baseline_end_fen?: number; scenario_end_fen?: number };
    text += ` · 未来${projection.days}天 · 基准估计 ${money(projection.baseline_end_fen)} · 假设情景 ${money(projection.scenario_end_fen)}`;
  }
  if (call.name === 'get_subscription_insights') text += ` · ${data?.total ?? 0}组关联记录，需本人核对`;
  if (call.name === 'get_transaction') text += ` · ${data?.counterparty || '交易对方'} · ${money(data?.amount_fen)}`;
  if (typeof result.as_of === 'string') text += `\n查询截止：${new Date(result.as_of).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })}（北京时间）`;
  return text;
}

type Prompt = { label: string; text: string };
const HOME_PROMPTS: Prompt[] = [
  { label: '🧾 最近的钱花在哪里', text: '帮我看看最近的支出' },
  { label: '🔁 帮我发起一笔转账', text: '我想发起一笔转账' },
  { label: '💳 查看我的账户与卡片', text: '查看我的账户与卡片' },
  { label: '↻ 查看即将扣款的订阅', text: '有哪些订阅即将扣款' },
];
const COMMON_PROMPTS: Prompt[] = [
  { label: '账单与订阅一起看', text: '先查看本月账单，再查看当前订阅及预计月费。' },
  { label: '日程与扣费一起看', text: '查看明天的日程和即将扣款的订阅，分别列出结果。' },
  { label: '筹备生日礼物', text: '帮我准备一个明天下午3点开始的定时任务，锁定150元活期预算。任务内容是：查看蛋糕店的商品和报价，请我选择商品；下单和付款由我确认。' },
  { label: '可用资金', text: '我现在有多少钱可以用？' },
  { label: '明天的安排', text: '明天有什么日程安排？' },
  { label: '北京时间', text: '现在北京时间几点？' },
  { label: '发起转账', text: '我想发起一笔转账' },
];

function promptsFor(context: NovaPageContext): Prompt[] {
  const prompts: Prompt[] = [];
  if (context.page === 'cards') {
    if (context.cards?.selected_card_id) {

      prompts.push({ label: '这张卡的限额', text: '这张卡的状态和限额是多少？' },
        { label: '锁卡预览', text: '帮我把这张卡临时锁上' });
    }
    prompts.push({ label: '我的卡片', text: '查看我的卡片状态和限额' });
  }
  if (context.page === 'subscriptions') {
    if (context.subscriptions?.selected_subscription_id) {

      prompts.push({ label: '下次扣费时间', text: '这个订阅什么时候扣费？' });
    }
    prompts.push({ label: '预计订阅月费', text: '我的订阅每月预计要花多少钱？' });
  }
  if (context.page === 'insights') {
    const workspace=context.bill_workspace;
    const selected=workspace?.selected;
    const selectedQuestions:Record<string,Prompt>={
      transaction:{label:'解释所选流水',text:'解释这笔选中流水的分类、标签和关联记录'},
      budget:{label:'所选预算预警',text:'这个预算用了多少，是否触发预警？'},
      anomaly:{label:'所选异常依据',text:'这项异常的依据和核对状态是什么？'},
      recurring:{label:'所选周期计划',text:'这项周期收支是否纳入预测，依据是什么？'},
      merchant:{label:'所选商户',text:'查看这个商户的别名和分类规则'},
      tag:{label:'所选标签',text:'查看这个标签及关联流水范围'},
      category_rule:{label:'所选分类规则',text:'查看这个商户分类规则的内容'},
    };
    if(selected)prompts.push(selectedQuestions[selected.type]);
    else if(context.selected)prompts.push(selectedQuestions.transaction);
    const groups:Record<string,Prompt[]>={
      budgets:[{label:'预算与预警',text:'查看当前预算月份的预算使用情况及超支预警'},{label:'设置月度预算',text:'我想设置当前预算月份的总预算，请先查询现有设置'}],
      anomalies:[{label:'待核对异常',text:'查看当前账期尚待核对的异常及依据'}],
      subscriptions:[{label:'订阅扣费差异',text:'核对当前账期的订阅扣费及差异'}],
      recurring:[{label:'周期收支',text:'查看我的周期收支及预测设置'}],
      cashflow:[{label:'未来现金流',text:'估计所选预测账户未来30天的现金流，说明计划与历史估计'}],
      history:[{label:'预测复盘',text:'查看保存的基准预测与实际收支偏差'}],
      merchants:[{label:'商户目录',text:'查看我的全部商户及别名'}],
      rules:[{label:'分类规则与标签',text:'查看我的全部分类规则与流水标签'}],
    };
    prompts.push(...(groups[workspace?.subsection||workspace?.section||'']||[
      {label:'解释当前账单',text:'解释当前筛选的账单'},
      {label:'支出变化依据',text:'当前账期的支出为什么变化？请给出商户与流水依据。'},
    ]));
  }
  if (context.shop) {

    if (context.shop.selected?.type === 'product') {

      prompts.push({ label: '所选商品报价', text: '这个商品多少钱，我选的数量总共多少钱？' });
    }
    if (context.shop.selected?.type === 'order') {

      prompts.push({ label: '这笔订单的付款状态', text: '这个订单付款了吗？' });
    }
    prompts.push({ label: '店铺商品', text: '这家店有哪些商品？' },
      { label: '我的店铺订单', text: '查看这家店我的订单和付款状态' });
  }
  if (context.calendar) {

    if (context.calendar.selected_event) {

      prompts.push({ label: '所选活动的时间地点', text: '这个活动什么时候举行，在哪里？' });
    }
    prompts.push({ label: '这一天的安排', text: '这一天有什么规划？' });
  }
  if(context.page==='wealth')prompts.push({label:'理财规划',text:'帮我做理财规划'},{label:'查债券基金',text:'推荐债券基金'},{label:'我的持仓',text:'查看我的理财持仓'});
  return prompts;
}

export default function NovaChat({ headerControls, name, userId, open, onClose, onNavigate, pageContext, onTransferActivity, promptRequest, onPromptHandled, onBillNavigate, onScheduledNavigate, prepareLogoutRef }: {
  headerControls?:HTMLElement|null; name: string; userId: string; open: boolean; onClose: () => void; pageContext: NovaPageContext;
  onNavigate: (section: 'transfer' | 'insights' | 'wealth' | 'cards' | 'subscriptions' | 'services') => void;
  onReviewCardOperation?: (operationId: string) => void;
  onTransferActivity?: () => void;
  promptRequest?: NovaPromptRequest | null;
  prepareLogoutRef: MutableRefObject<(() => Promise<void>) | null>;
  onPromptHandled?: (id: string) => void;
  onBillNavigate:(target:BillResultTarget)=>void;
  onScheduledNavigate: (taskId: string) => void;
}) {
  const presentation=useNovaPresentation();
  const [taskMeta,setTaskMeta]=useState<Record<string,TaskMeta>>({});
  const [placements,setPlacements]=useState<Record<string,string>>({});
  const refreshPresentation=async(session:string)=>{try{const {data}=await apiClient.get<(TaskMeta&{request_id?:string;position?:string})[]>(`/nova/presentation/${session}`);if(billSession.current!==session)return;setTaskMeta(Object.fromEntries(data.map(item=>[item.key,{...item,session}])));setPlacements(old=>({...old,...Object.fromEntries(data.filter(item=>item.position).map(item=>[item.key,item.position!]))}));}catch{setError('任务状态读取失败，请重新打开对话核对。');}};
  const metaFor=(key:string,label:string,destination:string,finished=false):TaskMeta=>({...taskMeta[key],key,label:taskMeta[key]?.label??label,destination,session:activeConversationId??'',ready:!!taskMeta[key]||finished,finished:!!taskMeta[key]?.finished||finished});
  const positionFor=(key:string,origin?:string|null)=>{const requestId=placements[key]??origin;const found=messages.findIndex(entry=>entry.role==='assistant'&&entry.request_id===requestId);return found<0?messages.length-1:found;};
  const [billResults,setBillResults]=useState<NovaBillResult[]>([]);
  // 一个对话维护一个任务空间；每条回复展示该轮新增或更新过的任务图。
  const [taskGraphs,setTaskGraphs]=useState<Record<string,TaskGraph[]>>({});
  const mergeTaskGraphs=(items:TaskGraph[])=>setTaskGraphs(previous=>{const next={...previous};const seen=new Set<string>();for(const graph of items){if(!seen.has(graph.request_id)){seen.add(graph.request_id);next[graph.request_id]=[];}next[graph.request_id]=[...next[graph.request_id].filter(item=>item.graph_id!==graph.graph_id),graph];}return next;});
  const mergeBillResults=(items:NovaBillResult[])=>setBillResults(previous=>[...new Map([...previous,...items].map(item=>[item.result_id,item])).values()]);
  // 模型查看过的理财产品：在对应回复下自动展示产品详情卡（非任务卡）。
  const [wealthViews,setWealthViews]=useState<NovaWealthProductView[]>([]);
  const mergeWealthViews=(items:NovaWealthProductView[])=>setWealthViews(previous=>[...new Map([...previous,...items].map(item=>[item.view_id,item])).values()]);
  const [billActions, setBillActions] = useState<NovaBillAction[]>([]);
  const handledPrompt = useRef<string | null>(null);
  const [wealthCards,setWealthCards]=useState<WealthCard[]>([]);
  const [messages, setMessages] = useState<Entry[]>([]);
  const [businessTurn, setBusinessTurn] = useState<NovaCompletedTurn|null>(null);
  const [businessFailure, setBusinessFailure] = useState<NovaFailedTurn|null>(null);
  const outboundPrompt = useRef<NovaPromptRequest|null>(null);
  const [input, setInput] = useState('');
  const [composerFocused, setComposerFocused] = useState(false);
  const [voiceBusy,setVoiceBusy]=useState(false);
  const [conversations, setConversations] = useState<NovaConversation[]>([]);
  const historyRevision = useRef(0);
  const removingConversation = useRef(false);
  const [activeConversationId, setActiveConversationId] = useState<string | null>(null);
  const speech=useNovaSpeech(`${userId}:${open}`);
  const [voiceReplyError,setVoiceReplyError]=useState<{id:string;message:string}|null>(null);
  const voiceLookupSeq=useRef(0);
  const [voiceMode,setVoiceMode]=useState(false);
  const voiceModeRef=useRef(voiceMode);voiceModeRef.current=voiceMode;
  const [queuedVoice, setQueuedVoice] = useState('');
  const [automaticSpeech, setAutomaticSpeech] = useState<{ id: string; text: string } | null>(null);
  const openRef=useRef(open);openRef.current=open;
  useEffect(()=>{setVoiceMode(false);setQueuedVoice('');setAutomaticSpeech(null);},[userId]);
  useEffect(() => { if (!open) { setQueuedVoice(''); setAutomaticSpeech(null); } }, [open]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [showHelp, setShowHelp] = useState(false);
  const { view: conversationView, setView: setConversationView, trigger: historyTrigger,
    anchor: conversationAnchor, closeAndFocus: closeConversationPopup } = useToolbarPopup<'actions' | 'history'>();
  const historyClose = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (conversationView === 'history') historyClose.current?.focus({ preventScroll: true });
  }, [conversationView]);
  useEffect(() => {
    const close = () => { setConversationView(null); setShowHelp(false); };
    window.addEventListener('nova-dismiss-menus', close);
    return () => window.removeEventListener('nova-dismiss-menus', close);
  }, [setConversationView]);
  useEffect(() => { setConversationView(null); }, [open, userId, setConversationView]);
  const prompts = [...promptsFor(pageContext), ...COMMON_PROMPTS];
  const contextKey = JSON.stringify({ ...pageContext, observed_as_of: undefined });
  useEffect(() => { setShowHelp(false); }, [contextKey]);
  const billSession = useRef<string | null>(null);
  billSession.current = activeConversationId;
  useEffect(() => {
    setBillActions([]);
    if (!activeConversationId) return;
    let live = true;
    void getNovaBillActions(activeConversationId).then(items => { if (live) setBillActions(items); })
      .catch(() => { if (live) setError('账单确认卡读取失败，请重新打开对话核对。'); });
    return () => { live = false; };
  }, [activeConversationId]);
  useEffect(()=>{
    setTaskGraphs({});
    if(!activeConversationId)return;
    let live=true;
    // 恢复已保存的执行规划图；读取失败时仍可查看对话。
    getNovaTaskGraphs(activeConversationId).then(items=>{if(live)mergeTaskGraphs(items);}).catch(()=>{});
    return()=>{live=false;};
  },[activeConversationId]);
  const graphSession=useRef<string|null>(null);
  graphSession.current=activeConversationId;
  // 卡片被确认、取消或完成后，任务图节点状态随卡片的实际状态刷新。
  const refreshTaskGraphs=()=>{
    const session=graphSession.current;
    if(!session)return;
    void getNovaTaskGraphs(session).then(items=>{if(graphSession.current===session)mergeTaskGraphs(items);}).catch(()=>{});
  };
  const onCardActivity=()=>{
    if (signingOut.current) return;
    onTransferActivity?.();refreshTaskGraphs();scheduleResume();
  };
  useEffect(()=>{
    setBillResults([]);
    if(!activeConversationId)return;
    let live=true;
    getNovaBillResults(activeConversationId).then(items=>{if(live)mergeBillResults(items);})
      .catch(()=>{if(live)setError('账单图表暂未恢复，原文字回答仍可查看，请重新打开对话重试。');});
    setWealthViews([]);
    getNovaWealthViews(activeConversationId).then(items=>{if(live)mergeWealthViews(items);}).catch(()=>{});
    return()=>{live=false;};
  },[activeConversationId]);
  const [loadingConversation, setLoadingConversation] = useState(true);
  const [executionQueue,setExecutionQueue]=useState<NovaExecutionQueue|null>(null);
  const [queueBusy,setQueueBusy]=useState(false);
  const queueLock=useRef(false);
  const queueSession=useRef<string|null>(null);
  queueSession.current=activeConversationId;
  useEffect(()=>{setExecutionQueue(null);if(!activeConversationId)return;let live=true;
    void getNovaExecutionQueue(activeConversationId).then(q=>{if(live)setExecutionQueue(q);}).catch(()=>{if(live)setError('多操作办理进度读取失败，请重新打开对话核对。');});
    return()=>{live=false;};},[activeConversationId]);
  useEffect(()=>{
    if(!open||busy||loadingConversation||!activeConversationId||!executionQueue||['completed','stopped','blocked'].includes(executionQueue.status))return;
    const session=activeConversationId;
    const token=localStorage.getItem('token');
    const isCurrent=()=>!!token&&!signingOut.current&&queueSession.current===session&&localStorage.getItem('token')===token;
    const timer=window.setTimeout(async()=>{
      if(!isCurrent()||queueLock.current||removingConversation.current)return;
      queueLock.current=true;setQueueBusy(true);
      try{
        const latest=await getNovaExecutionQueue(session);
        if(!latest||!isCurrent())return;
        const result=await advanceNovaExecutionQueue(session,latest.version);
        if(!isCurrent())return;
        const steps=result.execution_queue?.steps;
        setBusinessTurn({reply:result,sessionId:session,
          requestId:(steps && steps.length ? steps[steps.length-1].request_id : undefined)
            ??result.execution_queue?.request_id??crypto.randomUUID()});
      }catch{if(isCurrent()){
        try{const latest=await getNovaExecutionQueue(session);if(isCurrent())setExecutionQueue(latest);}
        catch{if(isCurrent())setError('办理进度读取失败，已暂停自动接续，请重新打开对话核对原任务。');}
      }}finally{queueLock.current=false;setQueueBusy(false);}
    },4000);
    return()=>window.clearTimeout(timer);
  },[activeConversationId,executionQueue,open,busy,loadingConversation]);
  const wealthSession=useRef<string|null>(null);
  useEffect(()=>{wealthSession.current=activeConversationId;setWealthCards([]);if(!activeConversationId)return;let live=true;void getNovaWealthCards(activeConversationId).then(cards=>{if(live)setWealthCards(cards);}).catch(()=>{if(live)setError('理财任务读取失败，请重新打开对话核对原任务。');});return()=>{live=false;};},[activeConversationId]);

  const [taskSession, setTaskSession] = useState<NovaTaskSession | null>(null);
  const request = useRef<AbortController | null>(null);
  const uncertainRetry = useRef<{ content: string; request: NovaTaskRequest; pageContext:NovaPageContext } | null>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const composerInput = useRef<HTMLInputElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const composerArea = useRef<HTMLDivElement>(null);
  const taskAnchors = useRef<Record<string, HTMLDivElement | null>>({});
  const [pinnedTaskIds, setPinnedTaskIds] = useState<string[]>([]);
  const signingOut = useRef(false);
  const nextConversationKey = 'nova-next-conversation:' + userId;
  function refreshConversationList() {
    const revision = historyRevision.current;
    void listNovaConversations().then(items => {
      if (historyRevision.current === revision) setConversations(items);
    }).catch(() => {});
  }
  useEffect(() => () => { request.current?.abort(); }, []);
  useEffect(() => {
    let cancelled = false;
    historyRevision.current++;
    setLoadingConversation(true);
    setMessages([]); setTaskSession(null); setActiveConversationId(null); setConversations([]);
    listNovaConversations().then(async items => {
      if (cancelled) return;
      setConversations(items);
      const preparedId = localStorage.getItem(nextConversationKey);
      const readable = items.filter(item => !item.unavailable);
      const sessionId = preparedId === null ? readable[0]?.session_id : readable.find(item => item.session_id === preparedId)?.session_id;
      if (!sessionId) return;
      const [conversation, session] = await Promise.all([getNovaConversation(sessionId), getNovaTaskSession(sessionId)]);
      if (!cancelled) {
        setActiveConversationId(sessionId);
        setMessages(conversation.messages);
        setTaskSession(session);
      }
    }).then(() => {
      if (!cancelled && !signingOut.current) localStorage.removeItem(nextConversationKey);
    }).catch(() => { if (!cancelled) setError('读取历史对话失败，请稍后重试。'); })
      .finally(() => { if (!cancelled) setLoadingConversation(false); });
    return () => { cancelled = true; };
  }, [nextConversationKey]);
  const visibleTasks = taskSession?.transfer_tasks.filter(task => task.status !== 'CANCELLED') || [];
  const taskGroups = new Map<number, NovaTransferTask[]>();
  for (const task of visibleTasks) {
    let position = positionFor('transfer:'+task.chat_task_id,task.origin_request_id);
    if (position < 0) position = messages.findIndex(entry =>
      entry.role === 'assistant' && entry.content.includes(`任务 ${task.chat_task_id.slice(0, 8)}`));
    if (position < 0) position = messages.length - 1;
    taskGroups.set(position, [...(taskGroups.get(position) || []), task]);
  }
  const collectionGroups = new Map<number, CollectionCard[]>();
  for (const card of taskSession?.collection_cards || []) {
    let position = positionFor('collection:'+card.collection_id,card.origin_request_id);
    if (position < 0) position = messages.length - 1;
    collectionGroups.set(position, [...(collectionGroups.get(position) || []), card]);
  }
  const paymentRequestGroups = new Map<number, NovaPaymentRequestTask[]>();
  for (const task of taskSession?.payment_request_tasks || []) {
    let position = messages.findIndex(entry => entry.role === 'assistant' && entry.request_id === task.origin_request_id);
    if (position < 0) position = messages.length - 1;
    paymentRequestGroups.set(position, [...(paymentRequestGroups.get(position) || []), task]);
  }

  const scheduledGroups = new Map<number, NovaChatScheduledTask[]>();
  for (const task of taskSession?.scheduled_tasks || []) {
    let position = messages.findIndex(entry => entry.role === 'assistant' && entry.request_id === task.origin_request_id);
    if (position < 0) position = messages.length - 1;
    scheduledGroups.set(position, [...(scheduledGroups.get(position) || []), task]);
  }
  const shopGroups = new Map<number, NovaChatShopTask[]>();
  for (const task of taskSession?.shop_tasks || []) {
    let position = positionFor('shop:'+task.entry_id,task.origin_request_id);
    if (position < 0) position = messages.length - 1;
    shopGroups.set(position, [...(shopGroups.get(position) || []), task]);
  }
  const calendarGroups = new Map<number, NovaChatCalendarTask[]>();
  for (const task of taskSession?.calendar_tasks || []) {
    let position = positionFor('calendar:'+task.entry_id,task.origin_request_id);
    if (position < 0) position = messages.length - 1;
    calendarGroups.set(position, [...(calendarGroups.get(position) || []), task]);
  }
  const subscriptionGroups = new Map<number, NovaChatSubscriptionTask[]>();
  for (const task of taskSession?.subscription_tasks || []) {
    let position = positionFor('subscription:'+task.entry_id,task.origin_request_id);
    if (position < 0) position = messages.length - 1;
    subscriptionGroups.set(position, [...(subscriptionGroups.get(position) || []), task]);
  }
  const contactGroups = new Map<number, NovaChatContactTask[]>();
  for (const task of taskSession?.contact_tasks || []) {
    let position = positionFor('contact:'+task.entry_id,task.origin_request_id);
    if (position < 0) position = messages.length - 1;
    contactGroups.set(position, [...(contactGroups.get(position) || []), task]);
  }
  const cardOperationGroups = new Map<number, NovaChatCardTask[]>();
  for (const task of taskSession?.card_operations || []) {
    let position = positionFor('card:'+task.entry_id,task.origin_request_id);
    if (position < 0) position = messages.length - 1;
    cardOperationGroups.set(position, [...(cardOperationGroups.get(position) || []), task]);
  }

  useEffect(()=>{setTaskMeta({});setPlacements({});},[activeConversationId]);
  useEffect(()=>{if(activeConversationId)void refreshPresentation(activeConversationId);},[activeConversationId,taskSession,wealthCards,billActions]);
  useEffect(()=>{
    const released=(event:Event)=>{const detail=(event as CustomEvent<{session:string;key:string;message:string}>).detail;if(detail.session!==activeConversationId)return;const replyId='release-'+crypto.randomUUID();setExecutionQueue(null);setMessages(items=>[...items,{role:'assistant',content:detail.message,request_id:replyId}]);void refreshPresentation(detail.session);
      // 接管会推进会话版本；同步最新版本，否则下一条消息会因版本过期被拒。
      void getNovaTaskSession(detail.session).then(fresh=>{if(fresh.session_id===detail.session)setTaskSession(current=>current?.session_id===detail.session?fresh:current);}).catch(()=>{});};
    const updated=()=>{if(activeConversationId)void refreshPresentation(activeConversationId);};
    window.addEventListener('nova-task-released',released);window.addEventListener('nova-task-updated',updated);return()=>{window.removeEventListener('nova-task-released',released);window.removeEventListener('nova-task-updated',updated);};
  },[activeConversationId]);
  function updatePinnedTasks() {
    const viewport = body.current?.getBoundingClientRect();
    if (!viewport) return;
    const headerBottom = body.current?.closest('.agent-panel')?.querySelector('.agent-head')?.getBoundingClientRect().bottom ?? viewport.top;
    const visibleTop = Math.max(viewport.top, headerBottom);
    const next = visibleTasks.filter(task => !taskMeta['transfer:'+task.chat_task_id]?.released && task.missing_fields.length > 0 &&
      ['COLLECTING', 'NEEDS_SELECTION'].includes(task.status) &&
      (taskAnchors.current[task.chat_task_id]?.getBoundingClientRect().top ?? Infinity) < visibleTop + 8)
      .map(task => task.chat_task_id);
    setPinnedTaskIds(previous => previous.length === next.length && previous.every((id, index) => id === next[index])
      ? previous : next);
  }

  useEffect(() => {
    const frame = requestAnimationFrame(updatePinnedTasks);
    return () => cancelAnimationFrame(frame);
  }, [messages, taskSession, activeConversationId, open]);

  async function selectConversation(sessionId: string) {
    if (busy || loadingConversation || sessionId === activeConversationId) return;
    clearVoiceQueue();
    speech.stop();
    setLoadingConversation(true); setError(''); setShowHelp(false);
    try {
      const [conversation, session] = await Promise.all([getNovaConversation(sessionId), getNovaTaskSession(sessionId)]);
      setActiveConversationId(sessionId); setMessages(conversation.messages); setTaskSession(session);
      setInput(''); uncertainRetry.current = null;
      if (conversationAnchor.current?.contains(document.activeElement)) closeConversationPopup();
      else setConversationView(null);
    } catch { setError('读取历史对话失败，请稍后重试。'); }
    finally { setLoadingConversation(false); }
  }

  const hasTaskGraphs=Object.keys(taskGraphs).length>0;
  // 任务卡状态变化（含在卡片上取消）时刷新任务图；只依赖卡片状态本身。
  useEffect(()=>{if(hasTaskGraphs)refreshTaskGraphs();},[taskSession,wealthCards,billActions]);

  async function newConversation() {
    if (busy || loadingConversation) return;
    clearVoiceQueue();
    speech.stop();
    setLoadingConversation(true); setError(''); setShowHelp(false);
    try {
      const created = await createNovaConversation();
      setConversations(previous => [created, ...previous]); setActiveConversationId(created.session_id);
      setMessages([]); setTaskSession(null); setInput(''); uncertainRetry.current = null; setConversationView(null);
    } catch { setError('新建对话失败，请稍后重试。'); }
    finally { setLoadingConversation(false); }
  }
  // 业务模块各自消费已完成的模型结果，并以服务端状态为准更新任务卡。
  const turnInput={turn:businessTurn,failure:businessFailure,sessionRef:billSession};
  useNovaBillState(turnInput,{mergeResults:mergeBillResults,mergeGraphs:mergeTaskGraphs,
    refreshGraphs:refreshTaskGraphs,hasGraphs:hasTaskGraphs,setActions:setBillActions,setError});
  useNovaTaskState(turnInput,{setSession:setTaskSession,setError});
  useNovaWealthState(turnInput,{setCards:setWealthCards});
  useNovaQueueState(turnInput,setExecutionQueue);
  useEffect(()=>{
    if(!businessTurn||billSession.current!==businessTurn.sessionId)return;
    if(businessTurn.reply.wealth_product_views?.length)mergeWealthViews(businessTurn.reply.wealth_product_views);
  },[businessTurn]);
  useNovaPresentationState(turnInput,setPlacements);
  const businessContext=businessRequestContext(taskSession?.session_version);

  // 流式回答写入最后一条正在生成的 NOVA 消息。
  const updateDraft = (change: (draft: Entry) => Entry) => setMessages(previous => {
    const last = previous[previous.length - 1];
    return last?.streaming ? [...previous.slice(0, -1), change(last)] : previous;
  });
  //显示在前端的正在处理哪一步：
  const onEvent = (event: NovaStreamEvent) => {
    if (event.type === 'delta') updateDraft(draft => ({ ...draft, content: draft.content + event.text, status: undefined }));
    else if (event.type === 'reset') updateDraft(draft => ({ ...draft, content: '' }));
    else if (event.type === 'status') updateDraft(draft => ({ ...draft, status: event.text }));
    else if (event.type === 'plan') mergeTaskGraphs(event.graphs);
    else if (event.type === 'resume') return;
    else if (event.name !== 'describe_bank_capabilities' && TOOL_LABELS[event.name])
      updateDraft(draft => ({ ...draft, status: `正在处理：${TOOL_LABELS[event.name]}` }));
  };

  // 本人在任务卡上完成操作后，后端按原任务图继续执行等待这张卡的后续节点（例如转账确认后再分析余额）。
  // 是否续接只由后端按卡片实际状态判断；对话正在进行时先记下，等空闲后再请求。
  const resumePending = useRef(false);
  const resumeTimer = useRef<number | null>(null);
  const [resuming, setResuming] = useState(false);
  async function resumeTaskSpace() {
    const session = graphSession.current;
    if (!session || signingOut.current || removingConversation.current) return;
    if (request.current || queueLock.current) { resumePending.current = true; return; }
    speech.stop();
    resumePending.current = false;
    const controller = new AbortController();
    request.current = controller;
    setResuming(true);
    let requestId: string | null = null;
    const onResumeEvent = (event: NovaStreamEvent) => {
      if (event.type === 'resume') {
        requestId = event.request_id;
        setBusy(true); setError('');
        setMessages(previous => [...previous, { role: 'assistant', content: '', request_id: event.request_id, streaming: true, status: '任务卡已完成，正在继续后续步骤' }]);
      } else onEvent(event);
    };
    try {
      const voiceOutput = voiceModeRef.current;
      const reply = await continueNovaTaskSpace(session, controller.signal, pageContext, onResumeEvent, voiceOutput);
      if (!reply || controller.signal.aborted || graphSession.current !== session || !requestId) return;
      const finished = requestId;
      updateDraft(() => ({ role: 'assistant', content: reply.reply, request_id: finished, details: reply }));
      setBusinessTurn({ reply, sessionId: session, requestId: finished });
      if (voiceOutput) scheduleVoiceReply(finished, reply.voice_reply);
      refreshConversationList();
    } catch (failure: unknown) {
      const isCurrent = () => request.current === controller && !controller.signal.aborted && graphSession.current === session;
      if (!isCurrent()) return;
      if (requestId) {
        const originalId = requestId;
        updateDraft(current => current.request_id === originalId
          ? { ...current, content: '', status: '连接已中断，正在核对原回复' }
          : current);
        const saved = await getNovaConversation(session)
          .then(conversation => conversation.messages.find(entry => entry.role === 'assistant' && entry.request_id === originalId))
          .catch(() => undefined);
        if (!isCurrent()) return;
        refreshTaskGraphs();
        setBusinessFailure({sessionId:session,requestId:originalId});
        if (saved) {
          updateDraft(current => current.request_id === originalId ? saved : current);
          setError('');
          refreshConversationList();
          void getNovaBillResults(session).then(items => {
            if (graphSession.current === session) mergeBillResults(items.filter(item => item.request_id === originalId));
          }).catch(() => {});
          void getNovaWealthViews(session).then(items => {
            if (graphSession.current === session) mergeWealthViews(items.filter(item => item.request_id === originalId));
          }).catch(() => {});
          return;
        }
        setMessages(previous => previous.filter(entry => entry.request_id !== originalId || !entry.streaming));
      }
      setError(requestFeedback(failure));
    } finally {
      if (request.current === controller) { request.current = null; setBusy(false); }
      setResuming(false);
    }
  }
  const scheduleResume = () => {
    if (signingOut.current) return;
    if (resumeTimer.current !== null) window.clearTimeout(resumeTimer.current);
    resumeTimer.current = window.setTimeout(() => { resumeTimer.current = null; void resumeTaskSpace(); }, 600);
  };
  useEffect(() => { if (!busy && resumePending.current) scheduleResume(); }, [busy, queueBusy]);

  // 本轮来源的上下文由触发对话的模块先写入 outboundPrompt；send 只发送文本和会话上下文。
  async function send(text: string, inputMode: 'text' | 'voice' = 'text') {
    const content = text.trim();
    if (!content || signingOut.current || busy || queueLock.current || loadingConversation || request.current) return;
    speech.stop();
    if(voiceModeRef.current)speech.prepare();
    //外部提示词：
    const source = outboundPrompt.current?.text === text ? outboundPrompt.current : null;
    outboundPrompt.current = null;
    if (uncertainRetry.current?.content !== content || (source && uncertainRetry.current.request.request_id !== source.id)) {
      uncertainRetry.current = null;
    }
    const controller = new AbortController();
    request.current = controller;
    const newRequest: NovaTaskRequest = {
      request_id: source?.id??crypto.randomUUID(), session_id: source?.sessionId || activeConversationId || undefined,
      voice_output: voiceModeRef.current,
      input_mode: source?.supportButton ? 'support_button' : inputMode,
      ...businessContext,
    };
    //如果上一轮失败了，taskRequest用上一轮的
    const taskRequest = uncertainRetry.current?.content === content ? uncertainRetry.current.request : newRequest;
    //用户在看哪一页的快照：
    const requestPageContext=uncertainRetry.current?.content === content
      ? uncertainRetry.current.pageContext : source?.context || pageContext;
    // 流式输入输出相关代码：
    const pending: Entry[] = [
      { role: 'user', content, request_id: taskRequest.request_id },
      { role: 'assistant', content: '', request_id: taskRequest.request_id, streaming: true },
    ];
    const switchSession = !!taskRequest.session_id && taskRequest.session_id !== activeConversationId;
    let inserted = !switchSession;
    if (inserted) setMessages(previous => [...previous, ...pending]);
    if (!source?.supportButton) setInput('');
    setError(''); setBusy(true); setShowHelp(false);
    try {
      if (switchSession && taskRequest.session_id) {
        // A scheduled task owns a separate conversation and a separate funding hold.
        const target = taskRequest.session_id;
        const [conversation, session] = await Promise.all([getNovaConversation(target), getNovaTaskSession(target)]);
        if (controller.signal.aborted) return;
        if (activeConversationId) await presentation.flush(activeConversationId);
        if (controller.signal.aborted) return;
        setActiveConversationId(target); setTaskSession(session);
        setMessages([...conversation.messages, ...pending]); setConversationView(null);
        inserted = true;
      }
      //如果没有session这里新建一个
      if (!taskRequest.session_id) {
        const created = await createNovaConversation();
        taskRequest.session_id = created.session_id;
        setActiveConversationId(created.session_id);
        setConversations(previous => [created, ...previous]);
      }
      //先等待还没保存的内容写好
      await prepareNovaBusinessTurn(taskRequest,sessionId=>presentation.flush(sessionId));
      //正式发送给Nova:
      const reply = await streamNova(content, controller.signal, requestPageContext, onEvent, taskRequest);
      //把结果写到界面上：
      if (!controller.signal.aborted) {
        uncertainRetry.current = null;
        updateDraft(() => ({ role: 'assistant', content: reply.reply, sender: reply.sender, staff_number: reply.staff_number, request_id: taskRequest.request_id, details: reply }));
        const sessionId = taskRequest.session_id;
        if (sessionId) setBusinessTurn({reply,sessionId,requestId:taskRequest.request_id});
        if (taskRequest.voice_output && reply.sender !== 'support') scheduleVoiceReply(taskRequest.request_id, reply.voice_reply);
        refreshConversationList();
      }
    } catch (failure: unknown) {
      if (!controller.signal.aborted) {
        const status = (failure as { response?: { status?: number } }).response?.status;
        uncertainRetry.current = !status || status >= 500
          ? { content, request: taskRequest, pageContext:requestPageContext } : null;
        setError(requestFeedback(failure));
        if (!source?.supportButton) setInput(draft => draft || content);
        if (taskRequest.session_id) setBusinessFailure({sessionId:taskRequest.session_id,requestId:taskRequest.request_id});
        // 失败请求及其半截回答不进入下一轮上下文。
        if (inserted) setMessages(previous => previous[previous.length - 1]?.streaming ? previous.slice(0, -2) : previous.slice(0, -1));
      }
    } finally {
      if (!controller.signal.aborted) { setBusy(false); request.current = null; }
    }
  }
  function clearVoiceQueue() {
    setQueuedVoice('');
    setAutomaticSpeech(null);
  }

  function scheduleVoiceReply(id: string, text?: string | null) {
    if (!voiceModeRef.current || !openRef.current) return;
    if (text) setAutomaticSpeech({ id, text });
    else setVoiceReplyError({ id, message: '语音稿暂时不可用，请点击重试。' });
  }

  function switchVoiceMode(next: boolean) {
    voiceModeRef.current = next;
    setVoiceMode(next);
    if (next) {
      speech.prepare();
    } else {
      voiceLookupSeq.current++;
      speech.stop();
      if (queuedVoice) setInput(current => appendVoiceText(current, queuedVoice) ?? queuedVoice);
      clearVoiceQueue();
    }
    requestAnimationFrame(() => composerInput.current?.focus({ preventScroll: true }));
  }

  function fillPrompt(text: string) {
    if (voiceMode) switchVoiceMode(false);
    setInput(text);
    composerInput.current?.focus();
  }

  const blockedSending = busy || resuming || loadingConversation || queueBusy || queueLock.current;
  useEffect(() => {
    if (!open || !voiceMode || voiceBusy || loadingConversation) return;
    if (automaticSpeech) {
      setAutomaticSpeech(null);
      void speech.play(automaticSpeech.id, automaticSpeech.text);
      return;
    }
    if (!queuedVoice || blockedSending || request.current || speech.active !== null) return;
    setQueuedVoice('');
    void send(queuedVoice,'voice');
  }, [open, voiceMode, voiceBusy, loadingConversation, automaticSpeech, queuedVoice, blockedSending, speech.active]);

  function acceptVoiceText(text: string, autoSend: boolean) {
    if (!autoSend || !voiceModeRef.current) {
      const next = appendVoiceText(input, text);
      if (next === null) return 'too-long';
      setInput(next);
      composerInput.current?.focus({ preventScroll: true });
      return 'draft';
    }
    const next = appendVoiceText(queuedVoice, text);
    if (next === null) return 'too-long';
    if (queuedVoice || blockedSending || request.current || automaticSpeech || speech.active !== null) {
      setQueuedVoice(next);
      return 'queued';
    }
    void send(next,'voice');
    return 'sent';
  }

  async function toggleSpokenReply(entry: Entry, index: number) {
    if(voiceBusy)return;
    const lookup=++voiceLookupSeq.current;
    const id=entry.request_id??`message-${index}`;
    if(speech.active===id){speech.stop();return;}
    setVoiceReplyError(null);
    speech.prepare();
    try {
      const session=activeConversationId;
      const spoken=entry.details?.voice_reply || (session&&entry.request_id
        ? await getNovaVoiceReply(session,entry.request_id) : null);
      if(lookup!==voiceLookupSeq.current||session!==queueSession.current||!openRef.current)return;
      if(!spoken){setVoiceReplyError({id,message:'暂时无法生成这条回复的语音稿，请稍后重试。'});return;}
      await speech.play(id,spoken);
    } catch {
      if(lookup===voiceLookupSeq.current)setVoiceReplyError({id,message:'语音稿生成失败，请稍后重试。'});
    }
  }

  async function removeConversation(target?: NovaConversation) {
    if (removingConversation.current) return;
    if (busy || loadingConversation || voiceBusy || queueLock.current || request.current) {
      setError('NOVA 正在处理，请稍后重试。');
      return;
    }
    const removesActive = !target || activeConversationId === target.session_id;
    removingConversation.current = true;
    historyRevision.current++;
    setLoadingConversation(true);
    setError('');
    try {
      if (target) await deleteNovaConversation(target.session_id);
      else await deleteAllNovaConversations();
      const remaining = target ? conversations.filter(item => item.session_id !== target.session_id) : [];
      setConversations(remaining);
      if (!removesActive) return;

      voiceLookupSeq.current++;
      speech.stop();
      clearVoiceQueue();
      setVoiceReplyError(null);
      uncertainRetry.current = null;
      resumePending.current = false;
      if (resumeTimer.current !== null) {
        window.clearTimeout(resumeTimer.current);
        resumeTimer.current = null;
      }
      setMessages([]);
      setTaskSession(null);
      setWealthCards([]);
      setActiveConversationId(null);
      setInput('');
      if (!target) {
        localStorage.removeItem(nextConversationKey);
        setConversationView(null);
        return;
      }

      const next = remaining[0];
      if (next) {
        try {
          const [conversation, session] = await Promise.all([
            getNovaConversation(next.session_id), getNovaTaskSession(next.session_id),
          ]);
          setMessages(conversation.messages);
          setTaskSession(session);
          setActiveConversationId(next.session_id);
        } catch { setError('读取历史对话失败，请稍后重试。'); }
      }
    } catch {
      setError(target ? '移除对话失败，请稍后重试。' : '关闭所有对话失败，请稍后重试。');
    } finally {
      removingConversation.current = false;
      setLoadingConversation(false);
    }
  }
  function submit(event: FormEvent) { event.preventDefault(); void send(input); }
  // 吉祥物跟随界面：还没有消息、显示“今天想办理什么？”时在正中间，有消息后移到右侧。
  const isNewConversation = messages.length === 0;
  const hasSavedContent = !isNewConversation || !!executionQueue ||
    billActions.length > 0 || billResults.length > 0 || wealthViews.length > 0 || wealthCards.length > 0 ||
    [taskGroups, collectionGroups, paymentRequestGroups, scheduledGroups, shopGroups,
      calendarGroups, subscriptionGroups, cardOperationGroups].some(group => group.size > 0);
  useLayoutEffect(() => {
    prepareLogoutRef.current = async () => {
      const token = localStorage.getItem('token');
      signingOut.current = true;
      request.current?.abort();
      resumePending.current = false;
      if (resumeTimer.current !== null) {
        window.clearTimeout(resumeTimer.current);
        resumeTimer.current = null;
      }
      const emptyConversation = hasSavedContent ? '' : activeConversationId ?? localStorage.getItem(nextConversationKey) ?? '';
      localStorage.setItem(nextConversationKey, emptyConversation);
      if (!hasSavedContent) return;
      setLoadingConversation(true);
      try {
        const created = await createNovaConversation({ timeout: 2500 });
        if (token && localStorage.getItem('token') === token) {
          localStorage.setItem(nextConversationKey, created.session_id);
        }
      } catch {
        // The empty selection still opens a blank chat if the service was unreachable at sign-out.
      }
    };
    return () => { prepareLogoutRef.current = null; };
  }, [activeConversationId, hasSavedContent, nextConversationKey, prepareLogoutRef]);
  const hasConversationContent = hasSavedContent || !!error;
  const showExamples = !hasConversationContent && !loadingConversation && !busy;
  useLayoutEffect(() => {
    const area = composerArea.current;
    const viewport = body.current;
    const panel = area?.parentElement;
    if (!open || !hasConversationContent || !area || !viewport || !panel) return;

    let height = 0;
    const updateClearance = () => {
      const nextHeight = area.offsetHeight;
      if (height === nextHeight) return;
      const wasAtEnd = viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop <= 2;
      height = nextHeight;
      panel.style.setProperty('--nova-composer-height', `${height}px`);
      if (wasAtEnd) viewport.scrollTop = viewport.scrollHeight;
    };
    updateClearance();
    const observer = new ResizeObserver(updateClearance);
    observer.observe(area);
    return () => {
      observer.disconnect();
      panel.style.removeProperty('--nova-composer-height');
    };
  }, [open, hasConversationContent]);
  useEffect(() => {
    if (hasConversationContent) bottom.current?.scrollIntoView({ block: 'nearest' });
  }, [messages, busy, open, hasConversationContent]);
  const mascotState: NovaMascotState = busy ? 'thinking' : (composerFocused || input.trim() ? 'typing' : 'waiting');
  useEffect(() => {
    if (!promptRequest || promptRequest.userId !== userId || handledPrompt.current === promptRequest.id
        || !open || busy || loadingConversation || queueBusy || queueLock.current || request.current) return;
    handledPrompt.current = promptRequest.id;
    if (promptRequest.openOnly && promptRequest.sessionId) {
      void selectConversation(promptRequest.sessionId);
    } else {
      outboundPrompt.current = promptRequest;
      void send(promptRequest.text);
    }
    onPromptHandled?.(promptRequest.id);
  }, [promptRequest, userId, open, busy, loadingConversation, queueBusy]);
  if (!open) return null;
  const handoffButton = <button type="button" className="nova-handoff-button toolbar-round" aria-label="人工接管"
    title="人工接管 · 转到工作台继续，取消尚未开始的后续任务" disabled={busy || loadingConversation || queueBusy || !activeConversationId || !presentation.canHandoff(activeConversationId)}
    onClick={() => { if (activeConversationId) void presentation.handoff(activeConversationId); }}>
    <ToolbarIcon name="hand" />
  </button>;
  const historyRemovalDisabled = busy || loadingConversation || voiceBusy || queueBusy;
  async function confirmConversationRemoval(target?: NovaConversation) {
    const title = target ? '永久移除这段对话？' : '关闭所有对话？';
    const subject = target ? `“${target.title}”的` : '所有 NOVA 对话的';
    const accept = target ? '确认永久移除' : '确认关闭所有对话';
    const confirmed = await presentation.confirm(title,
      `将永久删除${subject}聊天记录及相关草稿。已完成的银行交易和账户余额保留。`, accept);
    if (confirmed) await removeConversation(target);
    requestAnimationFrame(() => historyTrigger.current?.focus({ preventScroll: true }));
  }
  const conversationControl = <div className="toolbar-popup-anchor" ref={conversationAnchor}>
    <button ref={historyTrigger} type="button" className="nova-history-toggle" aria-expanded={!!conversationView}
      aria-controls={conversationView === 'history' ? 'nova-history' : conversationView ? 'conversation-menu' : undefined}
      onClick={() => { setConversationView(conversationView ? null : 'actions'); setShowHelp(false); }}>
      对话 <span className="nova-history-chevron"><ToolbarIcon name="chevron" /></span>
    </button>
    {conversationView === 'actions' && <div id="conversation-menu" className="toolbar-dropdown" role="group" aria-label="对话操作">
      <button type="button" disabled={busy || loadingConversation}
        onClick={() => { closeConversationPopup(); void newConversation(); }}><ToolbarIcon name="plus" />新建对话</button>
      <button type="button" onClick={() => setConversationView('history')}><ToolbarIcon name="history" />查看历史对话</button>
    </div>}
    {conversationView === 'history' && <nav id="nova-history" className="nova-conversation-nav" aria-label="NOVA 对话历史">
        <div className="nova-history-actions">
          <button type="button" ref={historyClose} className="history-dismiss" aria-label="关闭历史对话窗口"
            onClick={closeConversationPopup}><ToolbarIcon name="close" /></button>
          <strong>历史对话</strong>
          <button type="button" className="nova-history-close-all" disabled={historyRemovalDisabled || !conversations.length}
            onClick={() => void confirmConversationRemoval()}>关闭所有对话</button>
        </div>
        <div className="nova-conversation-list">
          {!conversations.length && <p className="history-empty">暂无历史对话</p>}
          {conversations.map(conversation => <div className="nova-history-item" key={conversation.session_id}><button type="button"
            className={conversation.session_id === activeConversationId ? 'active' : ''}
            aria-current={conversation.session_id === activeConversationId ? true : undefined}
            disabled={busy || loadingConversation || conversation.unavailable} onClick={() => {
              if (conversation.session_id === activeConversationId) {
                closeConversationPopup();
              } else void selectConversation(conversation.session_id);
            }}
            onPointerEnter={event => {
              const button = event.currentTarget;
              if (button.scrollWidth > button.clientWidth) button.title = conversation.title;
            }} onPointerLeave={event => event.currentTarget.removeAttribute('title')}
            >{conversation.title}</button><button className="nova-history-remove" type="button" aria-label={`删除对话：${conversation.title}`}
              disabled={historyRemovalDisabled} onClick={() => void confirmConversationRemoval(conversation)}>×</button></div>)}
        </div>
      </nav>}
  </div>;
  return <aside id="nova-panel" className={hasConversationContent ? 'agent-panel has-conversation' : 'agent-panel'} aria-label="NOVA 对话"
    data-orb-pending={loadingConversation || undefined}>
      {!showExamples && <NovaMascot state={mascotState} started={!isNewConversation} />}
      <div className="agent-head"><div><div className="nova-title-row"><strong>NOVA</strong>{!headerControls&&conversationControl}{!headerControls&&handoffButton}</div><small>你的银行智能体</small></div><button className="icon-button" aria-label="收起 NOVA" onClick={()=>{speech.stop();onClose();}}>×</button></div>
      {headerControls&&createPortal(<>{conversationControl}{handoffButton}</>,headerControls)}
      <div className="nova-conversation-layout">
      <div className="nova-task-workbench" ref={presentation.setWorkbench} aria-label="展开的任务卡片" />
      <div className="agent-body" ref={body} onScroll={updatePinnedTasks}>
        {executionQueue&&<section className="nova-execution-queue" aria-label="多操作办理顺序">
          <strong>按以下顺序办理</strong>
          <ol>{executionQueue.steps.map(step=><li key={step.goal_id} aria-current={step.status==='waiting'?'step':undefined}>
            {step.objective} · {{pending:'待办理',running:'正在核对',waiting:'等待本人操作',completed:'已完成',blocked:'已暂停',stopped:'已停止'}[step.status]||step.status}
            {step.reply&&<details><summary>查看此步结果</summary><NovaMarkdown content={step.reply}/></details>}
            {step.status==='waiting'&&step.review_operation_id&&<small>请在对话中的卡片表单核对并本人确认</small>}
          </li>)}</ol>
          <p>{executionQueue.message}</p>
          {!['completed','stopped'].includes(executionQueue.status)&&<button type="button" disabled={busy||queueBusy} onClick={async()=>{
            if(!activeConversationId)return;
            try{setExecutionQueue(await stopNovaExecutionQueue(activeConversationId,executionQueue.version));}
            catch{setError('队列正在更新，请稍候再停止；已成交操作保留。');}
          }}>停止后续办理</button>}
        </section>}
        {pinnedTaskIds.length > 0 && <div className="nova-pinned-stack" aria-label="待补全的转账任务">
          <div className="nova-pinned-stack-content">
            {pinnedTaskIds.map(id => {
              const task = visibleTasks.find(item => item.chat_task_id === id);
              if (!task) return null;
              return <button type="button" key={id} className="nova-pinned-task" onClick={() =>
                taskAnchors.current[id]?.scrollIntoView({ behavior: 'smooth', block: 'start' })}>
                <strong>{task.recipient || '待填写收款人'} · {task.form.amount_yuan ? formatYuanText(task.form.amount_yuan) : '待填写金额'}</strong>
                <small>还需：{task.missing_fields.join('、')} · 点击查看任务卡</small>
              </button>;
            })}
          </div>
        </div>}
        {showExamples && <div className="nova-empty" aria-label={`${name}的银行助手`}><div className="eyebrow">YOUR AI BANKING AGENT</div><h1>今天想办理什么？</h1><p>查账、转账、管理财务，直接告诉 NOVA。</p><nav className="nova-topic-ribbon" aria-label="业务场景">
          {([['cards', '💳 账户与卡片'], ['insights', '🧾 账单洞察'], ['wealth', '📈 理财'], ['transfer', '🔁 转账'], ['subscriptions', '🔄 订阅'], ['services', '🛍️ 生活服务']] as const).map(([section, label]) =>
            <button key={section} type="button" data-destination={section} onClick={() => onNavigate(section)}>{label}</button>)}
        </nav><div className="nova-empty-orb"><NovaMascot state={mascotState} started={false} /></div></div>}
        <div className="nova-messages" aria-live="polite">
          {!messages.some(entry => entry.role === 'assistant') && billActions.map(card => <NovaTaskSlot key={'bill:'+card.action_id} meta={metaFor('bill:'+card.action_id,card.title,'insights',card.status!=='pending')}><NovaBillCard key={card.action_id} card={card} disabled={busy || loadingConversation || queueBusy}
            onUpdated={updated => { if (billSession.current === updated.session_id) setBillActions(items => items.map(item => item.action_id === updated.action_id ? updated : item)); }} onActivity={onCardActivity} /></NovaTaskSlot>)}
          {messages.map((entry, index) => {
            const resultCards = entry.role === 'assistant'
              ? billResults.filter(card => card.request_id === entry.request_id).sort((a, b) => (a.position ?? 0) - (b.position ?? 0))
              : [];
            const foldReply = resultCards.length > 0 && !entry.streaming;
            const MessageContainer = foldReply ? 'details' : 'div';
            return <div key={`${entry.request_id || index}-${entry.role}-${index}`} className="nova-turn-entry">
            {entry.role==='assistant'&&entry.request_id&&taskGraphs[entry.request_id]?.length?<NovaTaskGraph
              key={'space:'+entry.request_id} graphs={taskGraphs[entry.request_id]} streaming={entry.streaming}
              linkedCards={ids=>presentation.linkedCards(activeConversationId??'',ids)}
              onRevealCard={key=>presentation.revealCard(activeConversationId??'',key)}/>:null}
            {resultCards.map(card=>
              <ContentBoundary key={card.result_id} fallback={<section className="nova-bill-result">
                <p role="alert">账单结果卡暂时无法显示。</p>
                <p>{card.summary}</p>
                <button type="button" className="secondary" onClick={() => onBillNavigate(card.target)}>到工作台查看最新数据</button>
              </section>}>
                <Suspense fallback={<p role="status">正在加载账单结果…</p>}>
                  <NovaBillResults card={card} onNavigate={onBillNavigate}/>
                </Suspense>
              </ContentBoundary>)}
            {entry.sender === 'support' ? <div>
              <div className="nova-support-divider">已接入人工服务</div>
              <div className="nova-support-message">
              <img src="/support-avatar.jpg" width="44" height="44" alt="" />
              <div><small>人工客服{entry.staff_number}</small><p>{entry.content}</p></div>
              </div>
            </div> : showNovaMessage(entry)&&<MessageContainer className={`nova-message nova-${entry.role}`}>
            {foldReply && <summary className="nova-bill-reply-toggle">查看详情</summary>}
            <small>{entry.role === 'user' ? '你' : 'NOVA'}</small>
            {entry.role === 'assistant' ? (entry.content ? (
              <NovaMarkdown content={entry.content} disabled={busy||loadingConversation||!!entry.streaming}
                  onStartPlanning={()=>{void send('我确认进入理财规划，请开始新的理财规划任务');}} onConversation={id=>{if(id===activeConversationId)body.current?.scrollTo({top:0,behavior:'smooth'});else void selectConversation(id);}} />) : null) : <p>{entry.content}</p>}
            {entry.role==='assistant'&&entry.content&&!entry.streaming&&<div className="nova-speech-controls">
              <button type="button" disabled={voiceBusy} onClick={()=>void toggleSpokenReply(entry,index)} aria-label={speech.active===(entry.request_id??`message-${index}`)?'停止朗读 NOVA 回复':'朗读 NOVA 回复'} aria-pressed={speech.active===(entry.request_id??`message-${index}`)}>
                {speech.active===(entry.request_id??`message-${index}`)?'■ 停止朗读':'▶ 朗读回复'}
              </button>
              {speech.error?.id===(entry.request_id??`message-${index}`)&&<small role="alert">{speech.error.message}</small>}
              {voiceReplyError?.id===(entry.request_id??`message-${index}`)&&<small role="alert">{voiceReplyError.message}</small>}
            </div>}
            {entry.role === 'assistant' && entry.content && !entry.streaming && activeConversationId && entry.request_id &&
              <NovaTurnAudit key={activeConversationId+':'+entry.request_id} sessionId={activeConversationId} requestId={entry.request_id} />}
            {entry.streaming && <p className="hint" role="status">{entry.status ? `${entry.status}…` : entry.content ? '▍' : '正在理解你的需求…'}</p>}
            {entry.details && <small>{entry.details.mode === 'replay' ? '已保存的回复' : entry.details.mode === 'offline' ? '离线模式' : '模型回答'}{visibleToolCalls(entry.details).length > 0 && ` · 处理记录 ${visibleToolCalls(entry.details).length} 项`}</small>}
            {entry.role === 'assistant' && entry.request_id && taskGraphs[entry.request_id]?.some(graph =>
              graph.nodes.some(node => node.status === 'failed' || node.status === 'skipped')) ?
              <small className="hint">部分步骤未完成，可展开任务规划核对</small> : entry.details?.grounding && <small className="hint">{({
              grounded: '依据后端结果生成',
              partial: '部分结果未核实，请查看处理记录',
              abstained: '尚无可核验的业务结果', blocked: '本次请求已停止处理',
            })[entry.details.grounding.status]}</small>}
            {visibleToolCalls(entry.details).map((call, callIndex) => <details key={callIndex}><summary>{TOOL_LABELS[call.name]}{!call.result.error ? '' : String(call.result.error).endsWith('_NO_CHANGE') ? '（无需修改）' : '（失败）'}</summary><p>{queryRecord(call)}</p></details>)}
            </MessageContainer>}
            {entry.role==='assistant'&&wealthViews.filter(view=>view.request_id===entry.request_id).sort((a,b)=>a.position-b.position).map(view=>
              <ContentBoundary key={view.view_id} fallback={<section className="card">
                <p role="alert">理财产品资料暂时无法显示。</p>
                <button type="button" className="secondary" onClick={() => onNavigate('wealth')}>前往理财工作台</button>
              </section>}>
                <Suspense fallback={<p role="status">正在加载产品详情…</p>}>
                  <NovaWealthProductView view={view}/>
                </Suspense>
              </ContentBoundary>)}
            {entry.role === 'assistant' && billActions.filter(card => positionFor('bill:'+card.action_id,card.request_id)===index).map(card => <NovaTaskSlot key={'bill:'+card.action_id} meta={metaFor('bill:'+card.action_id,card.title,'insights',card.status!=='pending')}><NovaBillCard key={card.action_id} card={card} disabled={busy || loadingConversation || queueBusy}
              onUpdated={updated => { if (billSession.current === updated.session_id) setBillActions(items => items.map(item => item.action_id === updated.action_id ? updated : item)); }} onActivity={onCardActivity} /></NovaTaskSlot>)}
            {taskGroups.get(index)?.map(task => <div key={task.chat_task_id} className="nova-task-anchor"
              ref={element => { taskAnchors.current[task.chat_task_id] = element; }}>
              <NovaTaskSlot key={'transfer:'+task.chat_task_id} meta={{
                ...metaFor('transfer:'+task.chat_task_id,'转账任务','transfer',['SUCCEEDED','CANCELLED','FAILED'].includes(task.status)),
                ...(task.task?.allowed_actions.includes('verify') ? {summary:'待身份验证',finished:false} : {}),
              }}><NovaTransferCard task={task} session={taskSession!}
                disabled={busy || loadingConversation}
                onUpdated={setTaskSession}
                onTransferActivity={onCardActivity} /></NovaTaskSlot>

          </div>)}
            {collectionGroups.get(index)?.map(card => <NovaTaskSlot key={'collection:'+card.collection_id} meta={metaFor('collection:'+card.collection_id,'收款申请','transfer',card.status!=='DRAFT')}><NovaCollectionCard key={card.collection_id}
              card={card} session={taskSession!} disabled={busy || loadingConversation}
              onUpdated={updated => setTaskSession(previous => previous ? { ...previous, ...updated } : null)}
              onActivity={onCardActivity} /></NovaTaskSlot>)}
            {paymentRequestGroups.get(index)?.map(task => <NovaTaskSlot key={'payment_request:'+task.entry_id} meta={metaFor('payment_request:'+task.entry_id,'收款申请','transfer')}><NovaPaymentRequestCard key={task.entry_id}
              task={task} sessionId={taskSession!.session_id}
              disabled={busy || loadingConversation} onUpdated={setTaskSession} onActivity={onCardActivity} /></NovaTaskSlot>)}
            {cardOperationGroups.get(index)?.map(task => <NovaTaskSlot key={'card:'+task.entry_id} meta={metaFor('card:'+task.entry_id,task.title||'卡片操作','cards',task.operation?.status==='COMPLETED')}><NovaCardOperationCard key={task.entry_id}
              task={task} sessionId={taskSession!.session_id}
              disabled={busy || loadingConversation}
              onUpdated={tasks => setTaskSession(previous => previous ? { ...previous, card_operations: tasks } : previous)}
              onActivity={onCardActivity} /></NovaTaskSlot>)}
            {scheduledGroups.get(index)?.map(task => <NovaTaskSlot key={'scheduled:'+task.entry_id}
              meta={{...metaFor('scheduled:'+task.entry_id,'定时任务','calendar',!!task.task?.completed),settled:!!task.task}}><NovaScheduledTaskCard key={'scheduled:'+task.entry_id}
              task={task} sessionId={taskSession!.session_id} disabled={busy || loadingConversation}
              onNavigate={onScheduledNavigate}
              onUpdated={tasks => setTaskSession(previous => previous ? { ...previous, scheduled_tasks: tasks } : previous)}
              onStart={started => { if (started.dispatch_request_id) {
                if (started.dispatch_pending === false && started.dispatch_session_id) {
                  void selectConversation(started.dispatch_session_id);
                  return;
                }
                outboundPrompt.current={id:started.dispatch_request_id,text:started.description,context:pageContext,userId,
                  sessionId:started.dispatch_session_id};
                void send(started.description);
              } }}
              onActivity={onCardActivity} /></NovaTaskSlot>)}
            {shopGroups.get(index)?.map(task => <NovaTaskSlot key={'shop:'+task.entry_id} meta={metaFor('shop:'+task.entry_id,'店铺订单','thirdParty',task.order?.status==='COMPLETED')}><NovaShopCard key={task.entry_id}
              task={task} sessionId={taskSession!.session_id} disabled={busy || loadingConversation}
              onUpdated={tasks => setTaskSession(previous => previous ? { ...previous, shop_tasks: tasks } : previous)}
              onActivity={onCardActivity} /></NovaTaskSlot>)}
            {calendarGroups.get(index)?.map(task => <NovaTaskSlot key={'calendar:'+task.entry_id} meta={metaFor('calendar:'+task.entry_id,'日程','calendar',!!task.event || !!task.deleted || task.status === 'COMPLETED')}><NovaCalendarCard key={task.entry_id}
              task={task} sessionId={taskSession!.session_id} disabled={busy || loadingConversation}
              onUpdated={tasks => setTaskSession(previous => previous ? { ...previous, calendar_tasks: tasks } : previous)}
              onActivity={onCardActivity} /></NovaTaskSlot>)}
            {subscriptionGroups.get(index)?.map(task => <NovaTaskSlot key={'subscription:'+task.entry_id} meta={metaFor('subscription:'+task.entry_id,'取消订阅','subscriptions',task.subscription?.status==='CANCELLED')}><NovaSubscriptionCancelCard key={task.entry_id}
              task={task} sessionId={taskSession!.session_id} disabled={busy || loadingConversation}
              onUpdated={tasks => setTaskSession(previous => previous ? { ...previous, subscription_tasks: tasks } : previous)}
              onActivity={onCardActivity} /></NovaTaskSlot>)}
            {contactGroups.get(index)?.map(task => <NovaTaskSlot key={'contact:'+task.entry_id} meta={metaFor('contact:'+task.entry_id,'联系人','transfer',task.status!=='DRAFT')}><NovaContactCard key={task.entry_id}
              task={task} sessionId={taskSession!.session_id} disabled={busy || loadingConversation}
              onUpdated={tasks => setTaskSession(previous => previous ? { ...previous, contact_tasks: tasks } : previous)}
              onActivity={onCardActivity} /></NovaTaskSlot>)}
            <div className="nova-wealth-timeline" aria-label="理财任务步骤">
            {wealthCards.filter(card=>positionFor('wealth:'+card.task_id,card.request_id)===index).map(card=><Suspense fallback={<p>正在读取理财任务…</p>} key={`${card.task_id}:${!!card.paused}:${card.draft_epoch??0}`}><NovaTaskSlot key={'wealth:'+card.task_id} meta={metaFor('wealth:'+card.task_id,'理财任务','wealth',!!card.closed||['assets','returns','detail','compare'].includes(card.command.kind))}><NovaWealthCard key={`${card.task_id}:${!!card.paused}:${card.draft_epoch??0}`} card={card} userId={userId} disabled={busy||loadingConversation} onUpdated={cards=>{if(wealthSession.current===card.nova_session_id)setWealthCards(cards);}} onActivity={onCardActivity}/></NovaTaskSlot></Suspense>)}
          </div>
          </div>;
          })}
          {error && <p className="nova-error" role="alert">{error}</p>}
          <div ref={bottom} />
        </div>
        </div>
      </div>
      <div className="nova-composer-area" ref={composerArea}>
      {showExamples && showHelp && <div className="agent-controls">
        <div id="nova-help" className="nova-help">
          <p>点击示例直接提问，会结合当前页面的筛选与选择。</p>
          <div className="nova-example-list" aria-label="示例提问">
            {prompts.map(prompt => <button type="button" key={prompt.text} className="nova-chip" disabled={busy || loadingConversation} onClick={() => void send(prompt.text)}>问：{prompt.label}</button>)}
          </div>
          <p>打开工作台，自行办理：</p>
          <div className="nova-workspace-links" aria-label="打开工作台">
            {(['transfer', 'insights', 'wealth'] as const).map((section, index) => <button type="button" key={section} onClick={() => { onNavigate(section); setShowHelp(false); }}>打开{['转账与收款', '账单洞察', '理财规划'][index]} <span aria-hidden="true">→</span></button>)}
          </div>
        </div>
      </div>}

      {showExamples && !showHelp && <div className={`nova-shortcuts${pageContext.page === 'home' ? ' has-home-prompts' : ''}`}
        role="group" aria-label={pageContext.page === 'home' ? '开始对话' : '快捷提问'}>
        <div className="nova-shortcut-row">
          {pageContext.page === 'home' ? HOME_PROMPTS.slice(0, 2).map(prompt =>
            <button type="button" key={prompt.text} className="nova-home-prompt" onClick={() => fillPrompt(prompt.text)}>
              {prompt.label}<span aria-hidden="true">↗</span>
            </button>) : prompts.slice(0, 2).map(prompt =>
            <button type="button" key={prompt.text} className="nova-chip" onClick={() => void send(prompt.text)}>问：{prompt.label}</button>)}
        </div>
        <div className="nova-shortcut-row">
          {HOME_PROMPTS.slice(2).map(prompt => <button type="button" key={prompt.text} className="nova-home-prompt"
            onClick={() => fillPrompt(prompt.text)}>{prompt.label}<span aria-hidden="true">↗</span></button>)}
        </div>
      </div>}
      <div className="nova-composer-row">
      <div className="nova-composer-main">
        <NovaVoiceInput key={userId} disabled={loadingConversation} pushToTalk={voiceMode}
          interruptible={speech.active !== null}
          onStart={()=>{voiceLookupSeq.current++;speech.stop();if(voiceMode)speech.prepare();}}
          onBusy={setVoiceBusy} onText={acceptVoiceText}>
          {(microphone, feedback, liveText) =>
        <form className={`agent-compose${voiceMode ? ' nova-push-to-talk' : ''}`} onSubmit={event=>{
          if (voiceMode || voiceBusy || blockedSending) event.preventDefault();
          else submit(event);
        }} onPointerMove={event=>{
          if (event.pointerType !== 'mouse') return;
          const surface = event.currentTarget;
          const bounds = surface.getBoundingClientRect();
          surface.style.setProperty('--nova-glass-pointer-x', `${event.clientX - bounds.left}px`);
          surface.style.setProperty('--nova-glass-pointer-y', `${event.clientY - bounds.top}px`);
        }}>
          <svg className="nova-glass-definitions" width="0" height="0" aria-hidden="true">
            <filter id="nova-composer-lens" x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
              <feImage href={COMPOSER_REFRACTION_MAP} preserveAspectRatio="none" result="refraction" />
              <feDisplacementMap in="SourceGraphic" in2="refraction" scale="22" xChannelSelector="R" yChannelSelector="G" />
            </filter>
          </svg>
          <NovaComposerFeedback>{feedback || (queuedVoice && !voiceBusy
            ? <div className="nova-voice-notice" role="status">已记录，将在当前回复结束后发送。</div> : null)}</NovaComposerFeedback>
          <div className="nova-composer-controls">
          <div className="nova-composer-field">
          <ComposerInput inputRef={composerInput} followTranscript={voiceMode && Boolean(liveText)}
            onFocus={() => setComposerFocused(true)} onBlur={() => setComposerFocused(false)}
            aria-label="向 NOVA 提问" aria-keyshortcuts={voiceMode ? 'Space' : undefined} maxLength={NOVA_MAX_INPUT}
            value={voiceMode && liveText ? liveText : input} disabled={loadingConversation} readOnly={voiceMode} onChange={event => setInput(event.target.value)}
            placeholder={voiceMode ? VOICE_PROMPT : '输入你的问题和需求'} />
          {voiceMode && !liveText && !input.trim() && <span className="nova-voice-prompt" aria-hidden="true">{VOICE_PROMPT}</span>}
          </div>
          {microphone}
          {!voiceMode && input.trim()
            ? <button type="submit" aria-label="发送" disabled={blockedSending || voiceBusy}>↑</button>
            : <button type="button" className="nova-mode-switch" aria-label={voiceMode ? '退出语音模式' : '开启语音模式'}
                aria-pressed={voiceMode} disabled={loadingConversation} onClick={() => switchVoiceMode(!voiceMode)}>
              <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                {voiceMode ? <><rect x="3" y="6" width="18" height="12" rx="2" /><path d="M7 10h.01M10.3 10h.01M13.7 10h.01M17 10h.01M8 14h8" /></>
                  : <path d="M5 10v4m3.5-7v10M12 4v16m3.5-13v10M19 10v4" />}
              </svg>
            </button>}
          </div>
        </form>}
        </NovaVoiceInput>
      </div>
      {showExamples && <button type="button" className="nova-help-toggle nova-composer-side-help" aria-expanded={showHelp} aria-controls={showHelp ? 'nova-help' : undefined} onClick={()=>{setShowHelp(value=>!value);setConversationView(null);}}>{showHelp?'收起示例':'更多示例'} <span aria-hidden="true">{showHelp?'−':'+'}</span></button>}
      </div>
      </div>
  </aside>;
}
