import { apiClient } from './api';
import type { BillQuery } from './bills';
import type { BankCard, CardAction, CardOperation, PaymentRequest, Subscription, TaskSnapshot, ScheduledTask } from './bank';
import type { CalendarEvent } from './calendar';

export type NovaPageContext = {
  version: 1;
  page: 'home' | 'transfer' | 'insights' | 'cards' | 'subscriptions' | 'wealth' | 'thirdParty';
  cards?: { selected_card_id?: string };
  subscriptions?: { selected_subscription_id?: string };
  shop?: {
    shop: 'flower' | 'cake';
    selected?: { type: 'product' | 'order'; id: string; quantity?: number };
  };
  calendar?: {
    visible_month: string;
    selected_date: string;
    timezone: string;
    selected_event?: { event_id: string; starts_at: string };
  };
  filters?: BillQuery;
  bill_workspace?: {
    section: 'overview'|'transactions'|'budgets'|'checks'|'forecast'|'organize';
    subsection?: 'anomalies'|'subscriptions'|'recurring'|'cashflow'|'history'|'merchants'|'rules';
    budget_month?: string;
    account_id?: string|null;
    selected?: {type:'transaction'|'budget'|'anomaly'|'recurring'|'merchant'|'category_rule'|'tag';id:string};
  };
  details?: { category?: string; tx_ids: string[]; page: number };
  selected?: { type: 'transaction'; id: string };
  observed_as_of?: string;
};

export type NovaMessage = { role: 'user' | 'assistant'; content: string; request_id?: string };
export type BillResultTarget = {
  section:'overview'|'transactions'|'budgets'|'checks'|'forecast'|'organize';
  subsection?:'anomalies'|'subscriptions'|'recurring'|'cashflow'|'history'|'merchants'|'rules'|null;
  query?:BillQuery|null;tx_id?:string|null;tx_ids?:string[];budget_month?:string|null;account_id?:string|null;
};
export type BillResultMetric = {label:string;amount_fen:number|null;text:string|null};
export type BillResultChart = {title:string;type:'bar'|'line';series:{name:string;points:{label:string;value_fen:number;target?:BillResultTarget|null}[]}[]};
export type NovaBillResult = {
  version:1;result_id:string;request_id:string;kind:string;position?:number;title:string;summary:string;as_of:string;
  scope:string[];notices:string[];metrics:BillResultMetric[];charts:BillResultChart[];
  rows:{title:string;description:string;badge:string;metrics:BillResultMetric[];progress:number|null;target:BillResultTarget|null}[];
  total:number|null;has_more:boolean;target:BillResultTarget;evidence_id:string;content_hash:string;compact_reply:boolean;
};
export type NovaTaskGraphNode = {
  id: string; goal: string; kind: 'query' | 'prepare' | 'await_user' | 'answer' | 'clarify';
  domains: string[]; domain_names: string[]; depends_on: string[]; done_when: string; level: number; task_ids?: string[];
  /** 该节点在这一轮被新增、修改或状态有变化 */
  changed?: boolean;
  status: 'planned' | 'done' | 'waiting_user' | 'cancelled' | 'failed' | 'skipped' | 'blocked' | 'not_started';
};
export type NovaTaskGraph = {
  graph_id: string; version: number; request_id: string; rationale: string;
  nodes: NovaTaskGraphNode[]; complex: boolean; outcome: 'planned' | 'completed' | 'waiting_user' | 'failed';
  state: 'planned' | 'completed' | 'waiting_user' | 'failed' | 'cancelled' | 'partially_cancelled' | 'incomplete';
};
export type NovaTaskSpace = { version: number; request_id: string | null; graphs: NovaTaskGraph[] };
export const getNovaTaskSpace=(sessionId:string)=>apiClient.get<NovaTaskSpace>(`/nova/conversations/${sessionId}/task-space`).then(r=>r.data);
export const getNovaTaskGraphs=(sessionId:string)=>apiClient.get<NovaTaskGraph[]>(`/nova/conversations/${sessionId}/task-graphs`).then(r=>r.data);
export const getNovaBillResults=(sessionId:string)=>apiClient.get<NovaBillResult[]>(`/nova/conversations/${sessionId}/bill-results`).then(r=>r.data);
export type NovaPromptRequest = { id: string; text: string; context: NovaPageContext; userId: string };
export type NovaBillAction = {
  action_id: string; request_id: string; session_id: string;
  status: 'pending' | 'completed' | 'cancelled' | 'expired';
  title: string; lines: string[]; expires_at: string; notice: string;
  fields?: {label:string;value?:string;before?:string;after?:string}[];
};
export const getNovaBillActions = (sessionId: string) =>
  apiClient.get<NovaBillAction[]>(`/nova/conversations/${sessionId}/bill-actions`).then(r => r.data);
export const decideNovaBillAction = (card: NovaBillAction, decision: 'confirm' | 'cancel') =>
  apiClient.post<NovaBillAction>(`/nova/conversations/${card.session_id}/bill-actions/${card.action_id}/decision`, { decision }).then(r => r.data);
export type NovaConversation = { session_id: string; title: string; created_at: string; updated_at: string };
export type NovaConversationDetail = NovaConversation & { messages: NovaMessage[] };
/** 聊天中的店铺订单：已下单时含订单（付款由本人在卡片中确认），否则为预填表单。 */
/** 聊天中的自定义定时任务：已创建时含任务视图，否则为预填表单。 */
export type NovaChatScheduledTask = {
  entry_id: string; origin_request_id: string; notice?: string | null; task?: ScheduledTask | null;
  prefill: { description?: string; run_date?: string; run_time?: string; lock_amount?: string; lock_account_id?: string };
};
export type NovaChatShopTask = {
  entry_id: string; origin_request_id: string; shop?: 'flower' | 'cake' | null; shop_name?: string | null;
  prefill: { product_id?: string; quantity?: number }; notice?: string | null;
  order?: { order_id: string; product_id: string; product_name: string; quantity: number; unit_price_fen: number;
    total_fen: number; status: string; payment_request_id?: string | null } | null;
};
/** 聊天中的日程：信息完整时已创建（event），否则为预填表单（prefill）。 */
export type NovaChatCalendarTask = {
  entry_id: string; origin_request_id: string; timezone: string; notice?: string | null;
  prefill?: { title?: string; start_date?: string; start_time?: string; end_date?: string; end_time?: string; location?: string; description?: string };
  event_id?: string | null; event?: CalendarEvent | null; deleted?: boolean;
  kind?: 'mutation'; action?: 'add' | 'modify' | 'delete'; status?: 'PENDING' | 'COMPLETED';
  filters?: Record<string, string | string[]>; changes?: Record<string, string>;
  targets?: { event_id: string; title: string; starts_at_local: string; ends_at_local?: string | null; location?: string; recurring?: boolean }[];
  result?: { event_id: string; title: string }[];
};
/** 聊天中的取消订阅任务：确认凭证只由本人页面向订阅接口获取。 */
export type NovaChatSubscriptionTask = {
  entry_id: string; origin_request_id: string; subscription_id?: string | null; subscription?: Subscription | null;
  merchant_name_hint?: string | null;
};
/** 聊天中的卡片任务：未生成预览时是可编辑表单，生成后由本人确认/验证。 */
export type NovaChatCardTask = {
  entry_id: string; origin_request_id: string; action: CardAction; card_id?: string | null;
  card?: BankCard | null; prefill: Record<string, string | boolean>; notice?: string | null;
  operation?: CardOperation | null;
};
export type NovaPaymentRequestTask = {
  entry_id: string; origin_request_id: string; action: 'cancel' | 'respond'; requests: PaymentRequest[];
};
export type NovaTaskSession = { session_id: string; session_version: number; transfer_tasks: NovaTransferTask[]; collection_cards: NovaCollectionCard[]; card_operations?: NovaChatCardTask[]; subscription_tasks?: NovaChatSubscriptionTask[]; calendar_tasks?: NovaChatCalendarTask[]; shop_tasks?: NovaChatShopTask[]; payment_request_tasks?: NovaPaymentRequestTask[]; scheduled_tasks?: NovaChatScheduledTask[] };

export async function listNovaConversations(): Promise<NovaConversation[]> {
  return apiClient.get<NovaConversation[]>('/bank/nova/conversations').then(response => response.data);
}
export async function createNovaConversation(): Promise<NovaConversation> {
  return apiClient.post<NovaConversation>('/bank/nova/conversations').then(response => response.data);
}
export async function getNovaConversation(sessionId: string): Promise<NovaConversationDetail> {
  return apiClient.get<NovaConversationDetail>(`/bank/nova/conversations/${sessionId}`).then(response => response.data);
}
export type NovaReply = {
  task_graphs?: NovaTaskGraph[];
  bill_result_cards?: NovaBillResult[];
  execution_queue?: NovaExecutionQueue | null;
  grounding?: {
    version: string;
    status: 'grounded' | 'partial' | 'abstained' | 'blocked';
    reason_codes: string[];
    sources: { evidence_id: string; tool: string; source: string; as_of: string | null; content_hash: string; outcome: string }[];
  };
  wealth_cards?: NovaWealthCard[];
  reply: string;
  mode: 'model' | 'offline';
  tool_calls: { name: string; result: Record<string, unknown> & { error?: string; local_time?: string; timezone?: string } }[];
  session_id?: string;
  session_version?: number;
  transfer_tasks?: NovaTransferTask[];
  collection_cards?: NovaCollectionCard[];
  payment_request_tasks?: NovaPaymentRequestTask[];
};

export type NovaExecutionQueue={queue_id:string;version:number;status:string;request_id:string;message:string;
  steps:{goal_id:string;objective:string;status:string;request_id:string;depends_on:string[];reply:string;review_operation_id?:string|null}[]};
export const getNovaExecutionQueue=(session:string)=>apiClient.get<NovaExecutionQueue|null>(`/nova/execution-queues/${session}`).then(r=>r.data);
export const advanceNovaExecutionQueue=(session:string,version:number)=>apiClient.post<NovaReply>(`/nova/execution-queues/${session}/advance`,{version},{timeout:95000}).then(r=>r.data);
export const stopNovaExecutionQueue=(session:string,version:number)=>apiClient.post<NovaExecutionQueue>(`/nova/execution-queues/${session}/stop`,{version}).then(r=>r.data);

export type NovaTransferTask = {
  chat_task_id: string; origin_request_id?: string | null; status: string; recipient?: string | null; amount_fen?: number | null;
  form: { recipient: string; amount_yuan: string;
    phone_masked?: string | null; card_masked?: string | null;
    payer_account_id: string; note: string;
    execution_mode: 'instant' | 'scheduled'; scheduled_at?: string | null };
  missing_fields: string[]; candidates: { candidate_id: string; label: string; kind: string }[];
  transfer_task_id?: string | null;
  task?: TaskSnapshot | null;
  /** 统一任务卡视图：卡片只按它渲染，本人与 NOVA 的修改都写到它背后的同一份数据。 */
  card: NovaTransferCardView;
};

/** 统一任务卡：所有业务共用的外层结构，fields 与 options 由各业务定义。 */
export type NovaTaskCard<Fields, Options> = {
  card_id: string; card_type: string; version: number; status: string;
  fields: Fields; options: Options; missing_fields: string[];
  editable: boolean; cancellable: boolean; agent_released: boolean;
};
/** 卡片上展示的银行计划信息；NOVA 读到的是同一份。 */
export type NovaTransferBankPlan = {
  phase: string; outcome: string; message: string | null; scheduled_at: string | null;
  confirmation: { recipient_name: string | null; recipient_account_masked: string | null; payer_card_masked: string | null;
    amount_fen: number | null; note: string | null; risk_level: string | null } | null;
  awaiting_user: string[];
};
export type NovaTransferCardFields = {
  recipient: string | null; amount_fen: number | null;
  recipient_phone_masked: string | null; recipient_card_masked: string | null;
  payer_account_id: string | null; payer_account_label: string | null; note: string | null;
  execution_mode: 'instant' | 'scheduled'; scheduled_at: string | null;
};
export type NovaTransferCardView = NovaTaskCard<NovaTransferCardFields, {
  candidates: { option_id: string; label: string; kind: string }[];
  /** 付款账户下拉框的全部选项，NOVA 按尾号或“另一张卡”换付款账户时从同一份列表中选择。 */
  payer_accounts: { option_id: string; label: string; account_type: string | null; available_fen: number | null; selected: boolean }[];
}> & { bank_plan: NovaTransferBankPlan | null };
/** 一次卡片修改：set 写入字段，clear 清空字段，select 勾选一个候选。与 NOVA 工具使用同一 Schema。 */
export type NovaTransferCardChanges = {
  set?: Partial<{ recipient: string; recipient_phone: string; recipient_card: string; amount_fen: number;
    payer_account_id: string; note: string; execution_mode: 'instant' | 'scheduled'; scheduled_at: string }>;
  clear?: ('recipient' | 'recipient_phone' | 'recipient_card' | 'amount' | 'payer_account_id' | 'note' | 'scheduled_at')[];
  select?: string;
};

export type NovaCollectionCard = {
  collection_id: string; origin_request_id: string; status: 'DRAFT' | 'SENT' | 'CANCELLED';
  requested_names: string[]; selected_payer_user_ids: string[];
  receive_account_id: string; amount_fen: number | null; split_equally: boolean; note: string;
  contacts: { contact_id: string; user_id: string; name: string; nickname: string | null; label: string }[];
  accounts: { account_id: string; card_masked: string; account_type: string }[];
  unknown_names: string[]; ambiguous_names: string[]; payment_request_ids?: string[];
};

export const refreshNovaCollection = (sessionId: string, collectionId: string, sessionVersion: number) =>
  apiClient.post<NovaTaskSession>(`/nova/task-sessions/${sessionId}/collections/${collectionId}/refresh`,
    { session_version: sessionVersion }).then(r => r.data);

export const linkNovaCardTask = (sessionId: string, entryId: string, operationId: string) =>
  apiClient.post<{ card_operations: NovaChatCardTask[] }>(`/nova/task-sessions/${sessionId}/card-tasks/${entryId}/operation`,
    { operation_id: operationId }).then(r => r.data.card_operations);
export const dismissNovaCardTask = (sessionId: string, entryId: string) =>
  apiClient.post<{ card_operations: NovaChatCardTask[] }>(`/nova/task-sessions/${sessionId}/card-tasks/${entryId}/dismiss`)
    .then(r => r.data.card_operations);

export const selectNovaSubscriptionTask = (sessionId: string, entryId: string, subscriptionId: string) =>
  apiClient.post<{ subscription_tasks: NovaChatSubscriptionTask[] }>(`/nova/task-sessions/${sessionId}/subscription-tasks/${entryId}/select`,
    { subscription_id: subscriptionId }).then(r => r.data.subscription_tasks);
export const dismissNovaSubscriptionTask = (sessionId: string, entryId: string) =>
  apiClient.post<{ subscription_tasks: NovaChatSubscriptionTask[] }>(`/nova/task-sessions/${sessionId}/subscription-tasks/${entryId}/dismiss`)
    .then(r => r.data.subscription_tasks);

export const linkNovaCalendarTask = (sessionId: string, entryId: string, eventId: string) =>
  apiClient.post<{ calendar_tasks: NovaChatCalendarTask[] }>(`/nova/task-sessions/${sessionId}/calendar-tasks/${entryId}/event`,
    { event_id: eventId }).then(r => r.data.calendar_tasks);
export const dismissNovaCalendarTask = (sessionId: string, entryId: string) =>
  apiClient.post<{ calendar_tasks: NovaChatCalendarTask[] }>(`/nova/task-sessions/${sessionId}/calendar-tasks/${entryId}/dismiss`)
    .then(r => r.data.calendar_tasks);
export const confirmNovaCalendarTask = (sessionId: string, entryId: string, changes: Record<string, string>) =>
  apiClient.post<{ calendar_tasks: NovaChatCalendarTask[] }>(`/nova/task-sessions/${sessionId}/calendar-tasks/${entryId}/confirm`, { changes })
    .then(r => r.data.calendar_tasks);

export const linkNovaShopTask = (sessionId: string, entryId: string, shop: 'flower' | 'cake', orderId: string) =>
  apiClient.post<{ shop_tasks: NovaChatShopTask[] }>(`/nova/task-sessions/${sessionId}/shop-tasks/${entryId}/order`,
    { shop, order_id: orderId }).then(r => r.data.shop_tasks);
export const dismissNovaShopTask = (sessionId: string, entryId: string) =>
  apiClient.post<{ shop_tasks: NovaChatShopTask[] }>(`/nova/task-sessions/${sessionId}/shop-tasks/${entryId}/dismiss`)
    .then(r => r.data.shop_tasks);

export const linkNovaScheduledTask = (sessionId: string, entryId: string, taskId: string) =>
  apiClient.post<{ scheduled_tasks: NovaChatScheduledTask[] }>(`/nova/task-sessions/${sessionId}/scheduled-tasks/${entryId}/task`,
    { task_id: taskId }).then(r => r.data.scheduled_tasks);
export const dismissNovaScheduledTask = (sessionId: string, entryId: string) =>
  apiClient.post<{ scheduled_tasks: NovaChatScheduledTask[] }>(`/nova/task-sessions/${sessionId}/scheduled-tasks/${entryId}/dismiss`)
    .then(r => r.data.scheduled_tasks);

export const sendNovaCollection = (sessionId: string, collectionId: string, payload: {
  session_version: number; payer_user_ids: string[]; receive_account_id: string;
  amount: number; split_equally: boolean; note: string;
}) => apiClient.post<NovaTaskSession>(`/nova/task-sessions/${sessionId}/collections/${collectionId}/send`, payload).then(r => r.data);

export type NovaTaskRequest = {
  request_id: string; session_id?: string; session_version?: number;
};



export async function getNovaTaskSession(sessionId: string) {
  return apiClient.get<NovaTaskSession>(`/nova/task-sessions/${sessionId}`).then(r => r.data);
}

export type NovaTaskCardResult = NovaTaskSession & { card_id: string; changed?: string[] };
/** 本人在任务卡上的修改；与 NOVA 的 manage_task_card 进入同一个服务端处理器。 */
export async function changeNovaTaskCard(sessionId: string, cardType: string, cardId: string, cardVersion: number,
                                         changes: NovaTransferCardChanges, requestId = crypto.randomUUID()): Promise<NovaTaskCardResult> {
  return apiClient.post<NovaTaskCardResult>(`/nova/task-sessions/${sessionId}/cards/${cardType}/${cardId}/changes`, {
    request_id: requestId, card_version: cardVersion, changes,
  }).then(response => response.data);
}
export async function cancelNovaTaskCard(sessionId: string, cardType: string, cardId: string, cardVersion: number,
                                         requestId = crypto.randomUUID()): Promise<NovaTaskCardResult> {
  return apiClient.post<NovaTaskCardResult>(`/nova/task-sessions/${sessionId}/cards/${cardType}/${cardId}/cancel`, {
    request_id: requestId, card_version: cardVersion,
  }).then(response => response.data);
}

export async function askNova(message: string, signal: AbortSignal, pageContext: NovaPageContext, taskRequest?: NovaTaskRequest): Promise<NovaReply> {
  const response = await apiClient.post<NovaReply>('/nova/chat', { message, page_context: pageContext, ...taskRequest }, {
    timeout: 95000, signal,
  });
  return response.data;
}

export type NovaStreamEvent =
  | { type: 'tool'; name: string }
  | { type: 'plan'; graphs: NovaTaskGraph[] }
  | { type: 'status'; text: string }
  | { type: 'delta'; text: string }
  | { type: 'reset' }
  | { type: 'resume'; request_id: string };

type NovaErrorDetail = { code?: string; message?: string };
/** 与 axios 错误同形，调用方沿用 response.data.detail 读取错误信息。 */
const novaError = (status: number, detail: NovaErrorDetail) => Object.assign(new Error(detail.message || 'NOVA 请求失败'), {
  response: { status, data: { detail } },
});

/**
 * 流式提问：先回调工具进度，后端核验后的正文通过 delta 发布；done 为完整结果。
 * 浏览器不支持读取响应流时退回一次性接口。
 */
export async function streamNova(message: string, signal: AbortSignal,
  pageContext: NovaPageContext, onEvent: (event: NovaStreamEvent) => void, taskRequest?: NovaTaskRequest): Promise<NovaReply> {
  const token = localStorage.getItem('token');
  const response = await fetch('/api/v1/nova/chat/stream', {
    method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify({ message, page_context: pageContext, ...taskRequest }),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    if (response.status === 401) localStorage.removeItem('token');
    throw novaError(response.status, typeof body?.detail === 'object' && body.detail ? body.detail : { message: '查询失败，请重新发送。' });
  }
  if (!response.body) return askNova(message, signal, pageContext, taskRequest);
  return readNovaStream(response.body, onEvent);
}

/** 逐条解析 SSE：done 返回完整结果，error 抛出，其余事件交给回调。 */
async function readNovaStream(body: ReadableStream<Uint8Array>, onEvent: (event: NovaStreamEvent) => void): Promise<NovaReply> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  for (;;) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value, { stream: !done });
    let boundary: number;
    while ((boundary = buffer.indexOf('\n\n')) >= 0) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const data = block.split('\n').filter(line => line.startsWith('data:')).map(line => line.slice(5).trim()).join('\n');
      if (!data) continue;
      const event = JSON.parse(data) as { type: string } & Record<string, unknown>;
      if (event.type === 'done') return event as unknown as NovaReply;
      if (event.type === 'error') throw novaError(503, event as NovaErrorDetail);
      onEvent(event as NovaStreamEvent);
    }
    if (done) throw novaError(503, { message: '连接中断，未收到完整回答，请重新发送。', code: 'NOVA_STREAM_INTERRUPTED' });
  }
}

/**
 * 本人在任务卡上完成操作后，请后端按原任务图继续执行后续节点。
 * 是否续接由后端按卡片实际状态判断；无需续接时返回 null，否则先回调 resume 事件再流式输出回答。
 */
export async function continueNovaTaskSpace(sessionId: string, signal: AbortSignal, pageContext: NovaPageContext,
  onEvent: (event: NovaStreamEvent) => void): Promise<NovaReply | null> {
  const token = localStorage.getItem('token');
  const response = await fetch(`/api/v1/nova/conversations/${sessionId}/task-space/continue`, {
    method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify({ page_context: pageContext }),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    if (response.status === 401) localStorage.removeItem('token');
    throw novaError(response.status, typeof body?.detail === 'object' && body.detail ? body.detail : { message: '后续步骤暂时无法继续。' });
  }
  if (!response.headers.get('content-type')?.includes('text/event-stream') || !response.body) return null;
  return readNovaStream(response.body, onEvent);
}

export interface NovaWealthCommand {
 kind:'assets'|'positions'|'returns'|'detail'|'compare'|'assessment'|'recommend'|'planning'|'purchase'|'redeem'|'resume'|'abandon'|'clarify';
 products:{product_id:string;product_version:number;name:string}[];
 name_query?:string|null;
 category?:string|null; cash_field?:'reserve'|'invest'|'total'|null; cash_yuan?:string|null;
 amounts_yuan:(string|null)[]; redemption_input:'units'|'market_value'|'holding_ratio';
 auto_prepare?:boolean;
 redemption_value?:string|null; redemption_mode:'standard'|'quick';
 period:'day'|'month'|'year'|'cumulative'; anchor_date?:string|null; question:string;
}
export interface NovaWealthCard {
 parent_task_id?:string;
 origin_kind?:'positions';
 task_id:string; version:number; nova_session_id:string; request_id:string; context_id:string;
 command:NovaWealthCommand; view_context?:NovaWealthView; closed:boolean; paused?:boolean; instruction?:{id:string;action:string;stage:string|null}; draft_epoch?:number; execution_plan_id?:string;
 pending_backtrack?:{token:string;stage:string;label:string;invalidated:string[]};
 reopen_stage?:string;
 reassess_open?:boolean;
}
export const getNovaWealthCards=(session:string)=>apiClient.get<NovaWealthCard[]>(`/nova/wealth-sessions/${session}`).then(r=>r.data);
export const updateNovaWealthCard=(card:NovaWealthCard,change:{execution_plan_id?:string;closed?:boolean;paused?:boolean;reset_draft?:boolean;backtrack_stage?:string;backtrack_token?:string;accept_backtrack?:boolean})=>
 apiClient.post<NovaWealthCard[]>(`/nova/wealth-sessions/${card.nova_session_id}/cards/${card.task_id}`,{version:card.version,...change}).then(r=>r.data);

export type NovaWealthView={search_mode?:'name'|'category';name_query?:string;search_category?:string;search_request_id?:string;selection_kind?:'positions'|'products';workflow?:'planning'|'target';workflow_request_id?:string;completed_stages?:string[];risk_answers?:Record<string,number>;cash_field?:'reserve'|'investment'|'total';cash_yuan?:string;amounts_yuan?:Record<string,string>;visible_products:NovaWealthCommand['products'];selected_products:NovaWealthCommand['products']};
const pendingWealthViews=new Map<string,Promise<unknown>>();
export function saveNovaWealthView(card:NovaWealthCard,view:NovaWealthView){
 const previous=pendingWealthViews.get(card.task_id);
 const next=(previous??Promise.resolve()).catch(()=>{}).then(()=>apiClient.post(`/nova/wealth-sessions/${card.nova_session_id}/cards/${card.task_id}/view`,{version:card.version,...view}));
 pendingWealthViews.set(card.task_id,next);void next.catch(()=>{});return next;
}
export async function flushNovaWealthView(taskId?:string){
  if(taskId)await pendingWealthViews.get(taskId);
  else await Promise.all(pendingWealthViews.values());
}

export const deleteNovaConversation=(session:string)=>apiClient.delete(`/bank/nova/conversations/${session}`);
