import type { EventCreate } from './calendar';
import { apiClient } from './api';
import { authenticationExpiredMessage, expireRequestSession } from '../utils/sessionAuthentication';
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

export type NovaMessage = { sender?: 'support'; staff_number?: string; role: 'user' | 'assistant'; content: string; request_id?: string };
export type BillResultTarget = {
  section:'overview'|'transactions'|'budgets'|'checks'|'forecast'|'organize';
  subsection?:'anomalies'|'subscriptions'|'recurring'|'cashflow'|'history'|'merchants'|'rules'|null;
  query?:BillQuery|null;tx_id?:string|null;tx_ids?:string[];budget_month?:string|null;account_id?:string|null;
};
export type BillResultMetric = {label:string;amount_fen:number|null;text:string|null};
export type BillResultChart = {title:string;type:'bar'|'line';series:{name:string;points:{label:string;value_fen:number;target?:BillResultTarget|null}[]}[]};
/** 模型选择展示的账单只读卡片：收支概览、预算使用情况、现金流预测。 */
export type NovaBillResult = {
  version:1;result_id:string;request_id:string;kind:'analysis'|'budgets'|'cashflow';position?:number;title:string;summary:string;as_of:string;
  scope:string[];notices:string[];metrics:BillResultMetric[];charts:BillResultChart[];
  rows:{title:string;description:string;badge:string;metrics:BillResultMetric[];progress:number|null;target:BillResultTarget|null}[];
  total:number|null;has_more:boolean;target:BillResultTarget;evidence_id:string;content_hash:string;
};
export type NovaTaskGraphNode = {
  id: string; goal: string; kind: 'query' | 'prepare' | 'answer' | 'clarify';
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
export const getNovaTaskGraphs=(sessionId:string)=>apiClient.get<NovaTaskGraph[]>(`/nova/conversations/${sessionId}/task-graphs`).then(r=>r.data);
/** 模型调用产品详情查询后自动展示的产品详情卡（非任务卡）。 */
export type NovaWealthProductView = {view_id:string;request_id:string;position:number;product_id:string;product_version:number|null;name:string;period:'1m'|'3m'|'1y'};
export const getNovaBillResults=(sessionId:string)=>apiClient.get<NovaBillResult[]>(`/nova/conversations/${sessionId}/bill-results`).then(r=>r.data);
export const getNovaWealthViews=(sessionId:string)=>apiClient.get<NovaWealthProductView[]>(`/nova/conversations/${sessionId}/wealth-views`).then(r=>r.data);
export type NovaPromptRequest = {
  id: string; text: string; context: NovaPageContext; userId: string;
  sessionId?: string; openOnly?: boolean; supportButton?: boolean;
};
export type NovaBillAction = {
  action_id: string; request_id: string; session_id: string;
  status: 'pending' | 'completed' | 'cancelled' | 'expired';
  title: string; lines: string[]; expires_at: string; notice: string;
  fields?: {label:string;value?:string;before?:string;after?:string}[];
  target?: BillResultTarget;
  card?: { card_id: string; card_type: 'bill'; version: number; status: string };
};
export const getNovaBillActions = (sessionId: string) =>
  apiClient.get<NovaBillAction[]>(`/nova/conversations/${sessionId}/bill-actions`).then(r => r.data);
/** 本人确认或取消账单确认卡；带上核对时的卡片版本，卡片已被 NOVA 替换内容时服务端拒绝。 */
export const decideNovaBillAction = (card: NovaBillAction, decision: 'confirm' | 'cancel') =>
  apiClient.post<NovaBillAction>(`/nova/conversations/${card.session_id}/bill-actions/${card.action_id}/decision`,
    { decision, card_version: card.card?.version }).then(r => r.data);
export type NovaConversation = { session_id: string; title: string; created_at: string; updated_at: string; unavailable?: boolean };
export type NovaConversationDetail = NovaConversation & { messages: NovaMessage[] };
/** 聊天中的店铺订单：已下单时含订单（付款由本人在卡片中确认），否则为预填表单。 */
/** 聊天中的自定义定时任务：已创建时含任务视图，否则为预填表单。 */
export type NovaChatScheduledTask = {
  entry_id: string; origin_request_id: string; notice?: string | null; task?: ScheduledTask | null;
  prefill: { description?: string; run_date?: string; run_time?: string; lock_amount_fen?: number; lock_account_id?: string };
  /** 统一任务卡视图：卡片只按它渲染，本人与 NOVA 的修改写入同一份数据。 */
  card?: NovaScheduledCardView;
};
export type NovaScheduledCardView = NovaTaskCard<{
  description: string | null; run_date: string | null; run_time: string | null; timezone: string;
  lock_amount_fen: number | null; lock_account_id: string | null;
}, { lock_accounts: { option_id: string; label: string; available_fen: number | null; selected: boolean }[] }>
  & { notice: string | null; awaiting_user: string[]; task: { task_id: string; description: string; status: string;
    scheduled_at: string; lock: Record<string, unknown> | null } | null };
export type NovaChatShopTask = {
  entry_id: string; origin_request_id: string; shop?: 'flower' | 'cake' | null; shop_name?: string | null;
  prefill: { product_id?: string; quantity?: number }; notice?: string | null;
  order?: { order_id: string; product_id: string; product_name: string; quantity: number; unit_price_fen: number;
    total_fen: number; status: string; payment_request_id?: string | null } | null;
  /** 统一任务卡视图：卡片只按它渲染，本人与 NOVA 的修改写入同一份数据。 */
  card?: NovaShopCardView;
};
export type NovaShopCardView = NovaTaskCard<{
  shop: 'flower' | 'cake' | null; shop_name: string | null; product_id: string | null; product_name: string | null;
  quantity: number | null; estimated_total_fen: number | null; payment_account_id: string | null; payment_account_label: string | null;
}, {
  shops: { option_id: 'flower' | 'cake'; label: string }[];
  products: { option_id: string; label: string; price_fen: number; description: string | null }[];
  payment_accounts: { option_id: string; label: string; available_fen: number | null; selected: boolean }[];
}> & { notice: string | null; payment_editable: boolean; awaiting_user: string[];
  payment_budget?: { status: 'active' | 'unavailable'; remaining_fen: number } | null;
  order: { order_id: string; product_name: string; quantity: number; unit_price_fen: number; total_fen: number;
    status: string; payment_request_id: string | null; refunded_fen: number | null } | null };
/** 聊天中的日程：信息完整时已创建（event），否则为预填表单（prefill）。 */
export type NovaChatCalendarTask = {
  entry_id: string; origin_request_id: string; timezone: string; notice?: string | null;
  prefill?: { title?: string; start_date?: string; start_time?: string; end_date?: string; end_time?: string; location?: string; description?: string };
  event_id?: string | null; event?: CalendarEvent | null; deleted?: boolean;
  kind?: 'mutation'; action?: 'add' | 'modify' | 'delete'; status?: 'PENDING' | 'COMPLETED';
  filters?: Record<string, string | string[]>; changes?: Record<string, string>;
  targets?: { event_id: string; title: string; starts_at_local: string; ends_at_local?: string | null; location?: string; recurring?: boolean }[];
  result?: { event_id: string; title: string }[];
  /** 统一任务卡视图（日程操作卡）：卡片只按它渲染，本人与 NOVA 的修改写入同一份数据。 */
  card?: NovaCalendarCardView;
};
export type NovaCalendarFields = { action: 'add' | 'modify' | 'delete'; timezone: string; title: string | null;
  start_date: string | null; start_time: string | null; end_date: string | null; end_time: string | null;
  location: string | null; description: string | null };
export type NovaCalendarCardView = NovaTaskCard<NovaCalendarFields, { targets: NonNullable<NovaChatCalendarTask['targets']> }>
  & { result: { event_id: string; title: string }[] | null };
/** 聊天中的取消订阅任务：确认凭证只由本人页面向订阅接口获取。 */
export type NovaChatSubscriptionTask = {
  entry_id: string; origin_request_id: string; subscription_id?: string | null; subscription?: Subscription | null;
  merchant_name_hint?: string | null; card: NovaSubscriptionCardView;
};
export type NovaSubscriptionCardView = NovaTaskCard<{ subscription_id: string | null; merchant_name: string | null }, {
  subscriptions: { option_id: string; label: string; amount_fen: number; currency: string; billing_cycle: string; selected: boolean }[];
}>;
/** 聊天中的银行卡任务：申请虚拟卡卡、选卡卡、综合卡三种，card.card_type 区分。 */
export type NovaChatCardTask = {
  entry_id: string; origin_request_id: string; kind: 'virtual' | 'select' | 'card'; title: string;
  action?: CardAction | null; card_id?: string | null; bank_card?: BankCard | null; notice?: string | null;
  operation?: CardOperation | null; card: NovaVirtualCardView | NovaCardSelectView | NovaCardOperationCardView;
};
type NovaCardOperationSummary = Pick<CardOperation, 'operation_id' | 'action' | 'status' | 'permission_level' | 'requires_mfa'
  | 'expires_at' | 'allowed_actions' | 'message' | 'changes'> & { batch_actions?: CardAction[] };
export type NovaVirtualCardView = NovaTaskCard<{ account_id: string | null; account_label: string | null },
  { accounts: { option_id: string; label: string; selected: boolean }[] }> & {
  card_type: 'card_virtual'; notice: string | null; operation: NovaCardOperationSummary | null };
export type NovaCardIntent = { tab: CardAction | null; status_action: CardAction | null; prefill: Record<string, string | boolean> };
export type NovaCardSelectView = NovaTaskCard<{ intent: NovaCardIntent; intent_summary: string | null; card_id: null },
  { cards: { option_id: string; label: string }[] }> & { card_type: 'card_select'; next_card_id?: string | null };
export type NovaCardOperationFields = {
  card_id: string | null; card_label: string | null; tab: CardAction | null; tab_label: string | null;
  status_action: CardAction | null; status_action_label: string | null;
  single_txn_limit?: string | null; daily_txn_limit?: string | null; credit_limit?: string | null;
  online_enabled?: boolean | null; atm_enabled?: boolean | null; overseas_enabled?: boolean | null; contactless_enabled?: boolean | null;
};
export type NovaCardOperationCardView = NovaTaskCard<NovaCardOperationFields, {
  tabs: { option_id: CardAction; label: string; available: boolean; selected: boolean; pending: boolean }[];
  status_actions: { option_id: CardAction; label: string; available: boolean; selected: boolean }[];
}> & { card_type: 'card_operation'; notice: string | null; pending_changes: string[]; blocking: string | null;
  operation: NovaCardOperationSummary | null };
export type NovaPaymentRequestTask = {
  entry_id: string; origin_request_id: string; action: 'cancel' | 'respond'; requests: PaymentRequest[];
  card: NovaPaymentRequestCardView;
};
export type NovaPaymentRequestCardView = NovaTaskCard<{
  action: 'cancel' | 'respond'; selected_count: number; payer_account_id?: string | null; payer_account_label?: string | null;
}, {
  requests: { option_id: string; label: string; amount_fen: number; note?: string | null; status: string;
    created_at: string; actionable: boolean; selected: boolean }[];
  payer_accounts?: { option_id: string; label: string; account_type?: string; available_fen?: number; selected: boolean }[];
}>;
/** 聊天中的联系人任务：新增、改备注、删除；保存和删除只在本人点击卡上的确认后生效。 */
export type NovaContactAction = 'add' | 'rename' | 'delete';
export type NovaContactCardView = NovaTaskCard<{
  name: string | null; phone_masked: string | null; card_masked: string | null; nickname: string | null;
  clear_nickname: boolean; target_name: string | null; selected: string[];
}, {
  contacts: { option_id: string; label: string; name: string; nickname: string | null; phone_masked: string | null;
    card_masked: string | null; selected: boolean }[];
}> & { action: NovaContactAction; action_label: string; notice: string | null; confirm_label: string;
  awaiting_user: string[]; result: { done: 'saved' | 'renamed' | 'deleted'; contacts: { contact_id: string; name: string; nickname: string | null }[] } | null };
export type NovaChatContactTask = { entry_id: string; origin_request_id: string; action: NovaContactAction; status: string; card: NovaContactCardView };
/** 联系人卡保存或删除后通知页面上的联系人列表重新读取。 */
export const CONTACTS_CHANGED_EVENT = 'nova-contacts-changed';
export type NovaTaskSession = { session_id: string; session_version: number; transfer_tasks: NovaTransferTask[]; collection_cards: NovaCollectionCard[]; card_operations?: NovaChatCardTask[]; subscription_tasks?: NovaChatSubscriptionTask[]; calendar_tasks?: NovaChatCalendarTask[]; shop_tasks?: NovaChatShopTask[]; payment_request_tasks?: NovaPaymentRequestTask[]; scheduled_tasks?: NovaChatScheduledTask[]; contact_tasks?: NovaChatContactTask[] };

export async function listNovaConversations(): Promise<NovaConversation[]> {
  return apiClient.get<NovaConversation[]>('/bank/nova/conversations').then(response => response.data);
}
export async function createNovaConversation(options?: { timeout: number }): Promise<NovaConversation> {
  return apiClient.post<NovaConversation>('/bank/nova/conversations', undefined, options).then(response => response.data);
}
export async function getNovaConversation(sessionId: string): Promise<NovaConversationDetail> {
  return apiClient.get<NovaConversationDetail>(`/bank/nova/conversations/${sessionId}`).then(response => response.data);
}
export type NovaReply = {
  sender?: 'support'; staff_number?: string;
  voice_reply?: string | null;
  task_graphs?: NovaTaskGraph[];
  bill_result_cards?: NovaBillResult[];
  wealth_product_views?: NovaWealthProductView[];
  execution_queue?: NovaExecutionQueue | null;
  grounding?: {
    version: string;
    status: 'grounded' | 'partial' | 'abstained' | 'blocked';
    reason_codes: string[];
    sources: { evidence_id: string; tool: string; source: string; as_of: string | null; content_hash: string; outcome: string }[];
  };
  wealth_cards?: NovaWealthCard[];
  reply: string;
  mode: 'model' | 'offline' | 'replay' | 'support';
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
  /** 统一任务卡视图：卡片只按它渲染，本人与 NOVA 的修改写入同一份数据。 */
  card?: NovaCollectionCardView;
};
export type NovaCollectionCardView = NovaTaskCard<{
  amount_fen: number | null; split_equally: boolean; note: string | null; receive_account_id: string | null;
  receive_account_label: string | null; payer_scope: string; requested_names: string[]; selected_payer_count: number;
  /** 每位付款人应付（分）；AA 时含本人均分。 */
  per_payer_fen: number | null; split_people?: number;
}, {
  payers: { option_id: string; label: string; name: string; nickname: string | null; selected: boolean }[];
  receive_accounts: { option_id: string; label: string; selected: boolean }[];
}> & { unknown_names: string[]; ambiguous_names: string[]; summary: string; sent_request_count: number; awaiting_user: string[] };

export const refreshNovaCollection = (sessionId: string, collectionId: string) =>
  apiClient.post<NovaTaskSession>(`/nova/task-sessions/${sessionId}/collections/${collectionId}/refresh`, {}).then(r => r.data);



export const createNovaCalendarTaskEvent = (sessionId: string, entryId: string, event: EventCreate) =>
  apiClient.post<{ calendar_tasks: NovaChatCalendarTask[] }>(`/nova/task-sessions/${sessionId}/calendar-tasks/${entryId}/create-event`, event)
    .then(r => r.data.calendar_tasks);
export const dismissNovaCalendarTask = (sessionId: string, entryId: string, cardVersion: number) =>
  cancelNovaTaskCard(sessionId, 'calendar', entryId, cardVersion).then(result => result.calendar_tasks ?? []);
/** 本人确认执行日程卡：服务端只按卡上保存的字段执行，cardVersion 防止确认时卡片已被改动。 */
export const confirmNovaCalendarTask = (sessionId: string, entryId: string, cardVersion: number) =>
  apiClient.post<{ calendar_tasks: NovaChatCalendarTask[] }>(`/nova/task-sessions/${sessionId}/calendar-tasks/${entryId}/confirm`, { card_version: cardVersion })
    .then(r => r.data.calendar_tasks);



/** 本人发出收款申请：服务端只按卡上保存的内容发送，cardVersion 防止发出时卡片已被改动。 */
export const sendNovaCollection = (sessionId: string, collectionId: string, cardVersion: number) =>
  apiClient.post<NovaTaskSession>(`/nova/task-sessions/${sessionId}/collections/${collectionId}/send`,
    { card_version: cardVersion }).then(r => r.data);

export type NovaTaskRequest = {
  request_id: string; session_id?: string; session_version?: number;
  voice_output?: boolean;
  /** 本轮消息来自语音识别时为 voice，后端据此提示模型人名可能被识别成同音字。 */
  input_mode?: 'text' | 'voice' | 'support_button';
};

export const getNovaVoiceReply = (sessionId: string, requestId: string) =>
  apiClient.post<{voice_reply:string|null}>(`/nova/conversations/${sessionId}/replies/${requestId}/voice`).then(r=>r.data.voice_reply);



export async function getNovaTaskSession(sessionId: string) {
  return apiClient.get<NovaTaskSession>(`/nova/task-sessions/${sessionId}`).then(r => r.data);
}

export type NovaTaskCardResult = NovaTaskSession & { card_id: string; card?: { version: number } | null; changed?: string[] };
/** 通用卡片修改：set 写入字段、clear 清空字段、select/deselect 勾选或取消勾选卡片选项。 */
export type NovaCardChanges = { set?: Record<string, unknown>; clear?: string[]; select?: string | string[]; deselect?: string | string[]; submit?: boolean; confirm?: boolean };
/** 本人在任务卡上的修改；与 NOVA 的 manage_task_card 进入同一个服务端处理器。 */
export async function changeNovaTaskCard(sessionId: string, cardType: string, cardId: string, cardVersion: number,
                                         changes: NovaTransferCardChanges | NovaCardChanges, requestId = crypto.randomUUID(),
                                         timeout?: number): Promise<NovaTaskCardResult> {
  return apiClient.post<NovaTaskCardResult>(`/nova/task-sessions/${sessionId}/cards/${cardType}/${cardId}/changes`, {
    request_id: requestId, card_version: cardVersion, changes,
  }, timeout ? { timeout } : undefined).then(response => response.data);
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


async function novaResponseError(response: Response, token: string | null, fallback: string) {
  const body = await response.json().catch(() => ({}));
  const error = { response: { status: response.status, data: body } };
  if (expireRequestSession(error, token ? 'Bearer ' + token : undefined)) {
    return novaError(response.status, { message: authenticationExpiredMessage });
  }
  return novaError(response.status,
    typeof body?.detail === 'object' && body.detail ? body.detail : { message: fallback });
}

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
  if (!response.ok) throw await novaResponseError(response, token, '查询失败，请重新发送。');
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
  onEvent: (event: NovaStreamEvent) => void, voiceOutput = false): Promise<NovaReply | null> {
  const token = localStorage.getItem('token');
  const response = await fetch(`/api/v1/nova/conversations/${sessionId}/task-space/continue`, {
    method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify({ page_context: pageContext, voice_output: voiceOutput }),
  });
  if (!response.ok) throw await novaResponseError(response, token, '后续步骤暂时无法继续。');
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
export const isWealthReadCommand = (kind: NovaWealthCommand['kind']) =>
  ['assets', 'positions', 'returns', 'detail', 'compare'].includes(kind);

export interface NovaWealthCard {
 parent_task_id?:string;
 origin_kind?:'positions';
 task_id:string; version:number; nova_session_id:string; request_id:string; context_id:string;
 command:NovaWealthCommand; view_context?:NovaWealthView; closed:boolean; paused?:boolean; instruction?:{id:string;action:string;stage:string|null}; draft_epoch?:number; execution_plan_id?:string;
 pending_backtrack?:{token:string;stage:string;label:string;invalidated:string[]};
 reopen_stage?:string;
 reassess_open?:boolean;
 /** 服务端表单：候选卡片、规划基准与配置方案；本人与 NOVA 改的是同一份，卡片按它渲染。 */
 form?:{candidate_groups?:unknown[];selected_families?:unknown[];baseline?:unknown;portfolio?:unknown;positions_page?:unknown;error?:string|null};
 /** 卡片的银行动作会话；后续核对与准备交易沿用它。 */
 action_session?:{session_id:string;version:number};
 /** 本人改变办理方式后，原卡关闭并指向新开的另一种卡。 */
 switched_to?:string;
 /** 交易方案已有提交、成交或待核实的部分，不能再修改方案或回退。 */
 execution_submitted?:boolean;
 switched_from?:string;
 /** 卡上下拉框与切换按钮的全部可选项；模型读卡时 options 中是同一份。 */
 form_options?:import('../components/Wealth/formOptions').WealthFormOptions;
}
export const getNovaWealthCards=(session:string)=>apiClient.get<NovaWealthCard[]>(`/nova/wealth-sessions/${session}`).then(r=>r.data);
export const updateNovaWealthCard=(card:NovaWealthCard,change:{execution_plan_id?:string;closed?:boolean;paused?:boolean;reset_draft?:boolean;backtrack_stage?:string;backtrack_token?:string;accept_backtrack?:boolean;switch_to?:'planning'|'recommend'})=>
 apiClient.post<NovaWealthCard[]>(`/nova/wealth-sessions/${card.nova_session_id}/cards/${card.task_id}`,{version:card.version,...change}).then(r=>r.data);

/** 卡上一张候选卡片（一只基金）：product_id 为当前显示的份额，shares 为可切换的全部份额。 */
export type NovaWealthViewProduct={product_id:string;product_version:number;name:string;bucket?:'cash_management'|'stable'|'growth'|null;family_id?:string;
  shares?:{product_id:string;product_version:number;share_class:'A'|'C'|null}[];
  /** 赎回卡上的一行持仓。 */
  position_key?:string;units?:string;redeemable_units?:string};
/** 规划卡上本人看到的候选池选择提示与配置建议，模型读到的是同一份。 */
export type NovaWealthSelectionHint={description:string;warning:string;required:string[];missing:string[]};
export type NovaWealthAllocation={cash_residual_fen:number;buckets:{bucket:string;current_fen:number|null;target_fen:number;target_ratio:string}[];
  positions:{product_id:string;name:string;bucket:string;current_fen:number;target_fen:number;role:string}[]};
export type NovaWealthView={search_mode?:'name'|'category';name_query?:string;search_category?:string;search_request_id?:string;selection_kind?:'positions'|'products';selection_reviewed?:boolean;completed_stages?:string[];risk_answers?:Record<string,number>;cash_field?:'reserve'|'investment'|'total';cash_yuan?:string;amounts_yuan?:Record<string,string>;visible_products:NovaWealthViewProduct[];selected_products:NovaWealthViewProduct[];selection_hint?:NovaWealthSelectionHint|null;redemption_inputs?:Record<string,Record<string,string>>;risk_adult?:boolean;chart_period?:'1m'|'3m'|'1y';allocation?:NovaWealthAllocation|null};
const pendingWealthWrites=new Map<string,Promise<unknown>>();
export function queueNovaWealthWrite<T>(taskId:string,write:()=>Promise<T>):Promise<T>{
 const previous=pendingWealthWrites.get(taskId);
 const next=(previous??Promise.resolve()).catch(()=>{}).then(write);
 pendingWealthWrites.set(taskId,next);
 const settled=()=>{if(pendingWealthWrites.get(taskId)===next)pendingWealthWrites.delete(taskId);};
 void next.then(settled,settled);
 return next;
}
export const saveNovaWealthView=(card:NovaWealthCard,view:Partial<NovaWealthView>)=>
 apiClient.post(`/nova/wealth-sessions/${card.nova_session_id}/cards/${card.task_id}/view`,{version:card.version,...view});
export async function flushNovaWealthView(taskId?:string){
  if(taskId)await pendingWealthWrites.get(taskId);
  else await Promise.all(pendingWealthWrites.values());
}

export const deleteNovaConversation=(session:string)=>apiClient.delete(`/bank/nova/conversations/${session}`);
export const deleteAllNovaConversations=()=>apiClient.delete('/bank/nova/conversations');
