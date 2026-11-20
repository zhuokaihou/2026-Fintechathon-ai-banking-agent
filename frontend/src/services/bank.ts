import { apiClient } from './api';

export interface User { user_id: string; name: string; phone: string; }
export interface AuthResponse { access_token: string; token_type: string; user: User; }
export interface Account { account_id: string; account_type: string; card_number: string; transfer_card_number?: string; balance: number; available_fen?: number; held_fen?: number; daily_transfer_used: number; daily_transfer_limit: number; }
export interface Recipient { user_id: string; name: string; nickname?: string | null; phone: string | null; card_masked?: string | null; account_id: string; bank: string; }
export interface Transaction { tx_id: string; type: string; amount: number; counterparty: string; note?: string; timestamp: string; status: string; }
export interface PaymentRequest {
  payment_request_id: string; requester_user_id: string; requester_name: string;
  payer_user_id: string; payer_name: string; receive_account_id: string;
  amount: number; amount_fen: number; currency: string; note?: string;
  status: 'PENDING' | 'ACCEPTED' | 'PAID' | 'REJECTED' | 'CANCELLED' | 'EXPIRED';
  state_version: number; expires_at: string; created_at: string; responded_at?: string;
}
export interface Subscription {
  subscription_id: string; debit_account_id: string; debit_account_label: string;
  merchant_name: string; amount: number; amount_fen: number; currency: string;
  billing_cycle: 'MONTHLY'; next_charge_at: string;
  status: 'ACTIVE' | 'CANCELLED'; state_version: number;
  source_transaction_id?: string; cancelled_at?: string;
}
export interface SubscriptionChargeResult {
  subscription: Subscription; transaction_id: string; charged_amount: number;
  duplicate: boolean; message: string;
}
/** 定时任务锁定的活期资金：remaining 在任务结束前不可被其他付款使用，returned 为结束后退回的部分。 */
export interface ScheduledLock {
  account_id:string;amount_fen:number;used_fen:number;remaining_fen:number;returned_fen:number;
  status:'HELD'|'CONSUMED'|'RELEASED';
}
export interface ScheduledTask {
  task_id:string;task_type:'custom'|'transfer';description:string;scheduled_at:string;
  status:string;completed:boolean;can_start:boolean;can_finish:boolean;can_cancel:boolean;
  dispatch_request_id:string|null;started_at:string|null;lock:ScheduledLock|null;
}
export const scheduledTasks=()=>apiClient.get<{items:ScheduledTask[];as_of:string}>('/scheduled-tasks').then(r=>r.data.items);
export const createScheduledTask=(description:string,scheduled_at:string,lock?:{amount:string;account_id:string})=>
  apiClient.post<ScheduledTask>('/scheduled-tasks',{description,scheduled_at,
    ...(lock?{lock_amount:lock.amount,lock_account_id:lock.account_id}:{})}).then(r=>r.data);
export const finishScheduledTask=(taskId:string)=>
  apiClient.post<ScheduledTask>(`/scheduled-tasks/${encodeURIComponent(taskId)}/finish`).then(r=>r.data);
export const cancelScheduledTask=(taskId:string)=>
  apiClient.post<ScheduledTask>(`/scheduled-tasks/${encodeURIComponent(taskId)}/cancel`).then(r=>r.data);
export const startScheduledTask=(taskId:string)=>
  apiClient.post<ScheduledTask>(`/scheduled-tasks/${encodeURIComponent(taskId)}/start`).then(r=>r.data);
export interface ConfirmationCard {
  card_id: string; plan_version: number; from_account: string; to_account: string;
  recipient_name: string; recipient_phone_masked?: string; amount: number; currency: string;
  payer_card_masked?: string | null; recipient_card_masked?: string | null;
  note?: string | null; note_source?: 'manual' | 'automatic' | 'cleared'; risk_level: string;
  scheduled_at?: string;
}
export interface OperationView {
  operation_id: string; status: string; amount: number; amount_fen: number; currency: string;
  from_account: string; to_account: string; bank_status?: string; bank_tx_id?: string; failure_code?: string;
  note?: string | null;
}
export interface TaskSnapshot {
  task_id: string; phase: string; outcome: string; state_version: number; plan_version: number;
  control_mode: string; control_epoch: number; cancel_requested: boolean; allowed_actions: string[];
  message: string; scheduled_at?: string; operation: OperationView; authorization: { authorization_id: string; status: string; risk_level: string };
  risk_reservation?: { reservation_id: string; status: string; amount_fen: number };
  confirmation_card?: ConfirmationCard;
}

export const login = (phone: string, password: string) => apiClient.post<AuthResponse>('/auth/login', { phone, password }).then(r => r.data);
export const register = (name: string, phone: string, password: string) => apiClient.post<AuthResponse>('/auth/register', { name, phone, password }).then(r => r.data);
export interface TotpStatus { enabled: boolean; }
export interface TotpEnroll { secret: string; otpauth_uri: string; qr_data_uri: string; }
export const totpStatus = () => apiClient.get<TotpStatus>('/auth/totp/status').then(r => r.data);
export const totpEnroll = () => apiClient.post<TotpEnroll>('/auth/totp/enroll').then(r => r.data);
export const totpConfirm = (code: string) => apiClient.post<TotpStatus>('/auth/totp/confirm', { code }).then(r => r.data);
/** 第二因素：验证器 TOTP 或绑定到具体操作的短信验证码。 */
export type SecondFactor = { method: 'totp' } | { method: 'sms'; challengeId: string };
export type SmsPurpose = 'transfer' | 'card' | 'wealth';
export interface SmsChallenge { challenge_id: string; phone_masked: string; expires_in: number; resend_after: number; }
export interface SmsInboxMessage { content: string; sent_at: string; }
export const sendSms = (purpose: SmsPurpose, referenceId: string) =>
  apiClient.post<SmsChallenge>('/auth/sms/send', { purpose, reference_id: referenceId }).then(r => r.data);
export const smsDevInbox = () => apiClient.get<SmsInboxMessage[]>('/auth/sms/dev-inbox').then(r => r.data);
export const accounts = (userId: string) => apiClient.get<Account[]>(`/accounts/${userId}/accounts`).then(r => r.data);
export const recipients = () => apiClient.get<Recipient[]>('/users/recipients').then(r => r.data);
export interface PhoneRecipientCandidate { account_id: string; label: string; name?: string; card_number?: string | null; phone_number?: string | null; preferred_mode?: 'card' | 'phone' | null; card_account_id?: string | null; phone_account_id?: string | null; }
export interface TransferHistoryRecipient { user_id: string; account_id: string; name: string; phone_masked: string | null; card_number: string | null; phone_number: string | null; card_account_id: string | null; phone_account_id: string | null; last_transfer_at: string; }
export interface TransferContact {
  contact_id: string; name: string; nickname: string | null; phone_masked: string | null; card_masked: string | null; bank: string;
}
export const resolveTransferRecipient = (name: string, mode: 'card' | 'phone', number: string, accountId?: string | null) =>
  apiClient.post<PhoneRecipientCandidate>('/users/recipients/resolve', { name, mode, number: number || null, account_id: accountId || null }).then(r => r.data);
export const listContacts = () => apiClient.get<TransferContact[]>('/users/contacts').then(r => r.data);
export const createContact = (
  lookup: { phone: string } | { card_number: string },
  accountId: string,
  nickname: string,
) => apiClient.post<TransferContact>('/users/contacts', {
  ...lookup, account_id: accountId, nickname: nickname || undefined,
}).then(r => r.data);
export const createManualContact = (payload: { name: string; phone?: string; card_number?: string; nickname?: string }) =>
  apiClient.post<TransferContact>('/users/contacts', payload).then(r => r.data);
export const resolveContact = (contactId: string) =>
  apiClient.post<PhoneRecipientCandidate[]>(`/users/contacts/${contactId}/resolve`).then(r => r.data);
export const renameContact = (contactId: string, nickname: string) =>
  apiClient.patch<TransferContact>(`/users/contacts/${contactId}`, { nickname }).then(r => r.data);
export const deleteContact = (contactId: string) =>
  apiClient.delete(`/users/contacts/${contactId}`);
export const transferRecipientHistory = () => apiClient.get<TransferHistoryRecipient[]>('/users/transfer-recipients/history').then(r => r.data);
export const clearTransferRecipientHistory = () => apiClient.delete('/users/transfer-recipients/history');
export const history = () => apiClient.get<Transaction[]>('/transactions/history').then(r => r.data);
export const paymentRequests = () => apiClient.get<PaymentRequest[]>('/payment-requests').then(r => r.data);
export const listSubscriptions = () => apiClient.get<Subscription[]>('/subscriptions').then(r => r.data);
export interface SubscriptionCancellationPreview {
  subscription: Subscription; confirmation_token: string; expires_at: string; message: string;
}
export const previewSubscriptionCancellation = (subscription: Subscription) =>
  apiClient.post<SubscriptionCancellationPreview>(`/subscriptions/${subscription.subscription_id}/cancel-preview`).then(r => r.data);
export const cancelSubscription = (subscription: Subscription, confirmationToken: string) =>
  apiClient.post<Subscription>(`/subscriptions/${subscription.subscription_id}/cancel`, {
    state_version: subscription.state_version,
    confirmation_token: confirmationToken,
  }).then(r => r.data);
// 仅订阅页调试使用，不注册为 NOVA 工具。
export const restoreSubscriptionForTesting = (subscription: Subscription) =>
  apiClient.post<Subscription>(`/subscriptions/${subscription.subscription_id}/restore-test`, {
    state_version: subscription.state_version,
  }).then(r => r.data);
export const simulateSubscriptionCharge = (subscription: Subscription, idempotencyKey: string) =>
  apiClient.post<SubscriptionChargeResult>(`/subscriptions/${subscription.subscription_id}/simulate-charge`, {
    state_version: subscription.state_version,
    idempotency_key: idempotencyKey,
  }).then(r => r.data);
export const createPaymentRequestBatch = (payload: {
  payer_user_ids: string[]; receive_account_id: string; amount: number;
  split_equally: boolean; note?: string; idempotency_key: string;
}) => apiClient.post<PaymentRequest[]>('/payment-requests/batch', payload).then(r => r.data);
export const acceptPaymentRequest = (request: PaymentRequest, payerAccountId: string) =>
  apiClient.post<TaskSnapshot>(`/payment-requests/${request.payment_request_id}/accept`, {
    state_version: request.state_version, payer_account_id: payerAccountId,
  }).then(r => r.data);
export const rejectPaymentRequest = (request: PaymentRequest) =>
  apiClient.post<PaymentRequest>(`/payment-requests/${request.payment_request_id}/reject`, { state_version: request.state_version }).then(r => r.data);
export const cancelPaymentRequest = (request: PaymentRequest) =>
  apiClient.post<PaymentRequest>(`/payment-requests/${request.payment_request_id}/cancel`, { state_version: request.state_version }).then(r => r.data);
export const createTransferTask = (payload: {
  request_id: string; operation_id: string; from_account: string; to_account: string;
  amount: number; note?: string | null; note_source?: 'manual' | 'automatic' | 'cleared';
  recipient_phone?: string; scheduled_at?: string;
  recipient_card_number?: string;
}) => apiClient.post<TaskSnapshot>('/tasks/transfers', payload).then(r => r.data);
export interface ChatReply {
  session_id: string; session_version: number; kind: string; message: string; mode: string;
  candidates: { candidate_id: string; kind: string; label: string }[]; task?: TaskSnapshot;
}
export interface ChatRequest {
  request_id: string; operation_id: string; message: string; session_id?: string;
  session_version?: number; candidate_id?: string; task_id?: string; state_version?: number;
}
export const createChatTask = (payload: ChatRequest) =>
  apiClient.post<ChatReply>('/tasks/messages', payload).then(r => r.data);
export const getConversation = (id: string) =>
  apiClient.get<ChatReply>(`/tasks/conversations/${id}`).then(r => r.data);
export const getTask = (taskId: string) => apiClient.get<TaskSnapshot>(`/tasks/${taskId}`).then(r => r.data);
export const confirmTask = (task: TaskSnapshot, requestId: string) =>
  apiClient.post<TaskSnapshot>(`/tasks/${task.task_id}/confirm`, {
    request_id: requestId, state_version: task.state_version, plan_version: task.plan_version,
  }).then(r => r.data);
export const acceptTask = (task: TaskSnapshot, requestId: string) =>
  apiClient.post<TaskSnapshot>(`/tasks/${task.task_id}/accept`, {
    request_id: requestId, state_version: task.state_version,
  }).then(r => r.data);
export const cancelTask = (task: TaskSnapshot, requestId: string) =>
  apiClient.post<TaskSnapshot>(`/tasks/${task.task_id}/cancel`, {
    request_id: requestId, state_version: task.state_version,
  }).then(r => r.data);
export const reconcileTask = (task: TaskSnapshot, requestId: string) =>
  apiClient.post<TaskSnapshot>(`/tasks/${task.task_id}/reconcile`, {
    request_id: requestId, state_version: task.state_version,
  }).then(r => r.data);
export const verifyTask = (task: TaskSnapshot, requestId: string, code: string, factor: SecondFactor = { method: 'totp' }) =>
  apiClient.post<TaskSnapshot>(`/tasks/${task.task_id}/verify`, {
    request_id: requestId, state_version: task.state_version,
    challenge_id: factor.method === 'sms' ? factor.challengeId : 'totp', proof: code, method: factor.method,
  }).then(r => r.data);



export const modifyTask = (task: TaskSnapshot, payload: {
  operation_id: string; from_account: string; to_account: string; amount: number;
  note: string | null; note_source: 'manual' | 'cleared';
}) => apiClient.post<TaskSnapshot>(`/tasks/${task.task_id}/modify`, {
  request_id: crypto.randomUUID(), state_version: task.state_version, ...payload,
}).then(r => r.data);

export type CardAction = 'card_apply_virtual' | 'card_set_transaction_limits' | 'card_adjust_credit_limit' | 'card_unlock'
  | 'card_report_lost' | 'card_lock' | 'card_cancel_virtual' | 'card_reissue' | 'card_set_channels' | 'card_batch_update';
export type CardStatus = 'ACTIVE' | 'LOCKED' | 'LOST' | 'CANCELLED';
export type CardChannelSwitch = 'online_enabled' | 'atm_enabled' | 'overseas_enabled' | 'contactless_enabled';
export type CardTransactionChannel = 'online' | 'pos' | 'contactless' | 'atm' | 'overseas';
export interface BankCard {
  card_id: string; account_id: string; account_label: string; card_type: 'DEBIT' | 'CREDIT';
  is_virtual: boolean; card_number: string; status: CardStatus; lock_reason?: string | null;
  credit_limit_fen?: number | null; credit_limit_cap_fen?: number | null;
  used_credit_fen: number; available_credit_fen?: number | null;
  single_txn_limit_fen: number; daily_txn_limit_fen: number; single_txn_cap_fen: number; daily_txn_cap_fen: number;
  state_version: number; lost_reported_at?: string | null; valid_thru?: string | null;
  online_enabled: boolean; atm_enabled: boolean; overseas_enabled: boolean; contactless_enabled: boolean;
  replaced_by_card_id?: string | null; cancelled_at?: string | null;
}
export interface CardChange { field: string; label: string; before?: boolean | number | string | null; after?: boolean | number | string | null; unit?: 'fen' | null; }
export interface CardOperation {
  operation_id: string; action: CardAction; status: string; permission_level: 'green' | 'yellow' | 'red';
  requires_confirmation: boolean; requires_mfa: boolean; digest: string; card_id?: string | null;
  card?: BankCard | null; changes: CardChange[]; result?: BankCard | null; error_code?: string | null;
  failed_verifications: number; expires_at: string; allowed_actions: string[]; message: string;
  /** 批量修改包含的动作（已按办理顺序）；单项操作为空。 */
  batch_actions?: CardAction[];
}
export interface CardOperationRequest {
  operation_id: string; action: CardAction; card_id?: string; account_id?: string;
  credit_limit?: string; single_txn_limit?: string; daily_txn_limit?: string;
  online_enabled?: boolean; atm_enabled?: boolean; overseas_enabled?: boolean; contactless_enabled?: boolean;
}
export interface CardAuthorization {
  auth_id: string; operation_id: string; card_id: string; amount_fen: number; merchant: string;
  channel: CardTransactionChannel; approved: boolean; decline_code?: string | null; tx_id?: string | null;
  authorized_at: string; message: string;
}
export const listCards = () => apiClient.get<BankCard[]>('/cards').then(r => r.data);
export const previewCardOperation = (payload: CardOperationRequest) =>
  apiClient.post<CardOperation>('/cards/operations', payload).then(r => r.data);
export const confirmCardOperation = (operation: CardOperation) =>
  apiClient.post<CardOperation>(`/cards/operations/${operation.operation_id}/confirm`, { digest: operation.digest }).then(r => r.data);
export const verifyCardOperation = (operation: CardOperation, proof: string, factor: SecondFactor = { method: 'totp' }) =>
  apiClient.post<CardOperation>(`/cards/operations/${operation.operation_id}/verify`,
    factor.method === 'sms' ? { proof, method: 'sms', challenge_id: factor.challengeId } : { proof }).then(r => r.data);
export const cancelCardOperation = (operation: CardOperation) =>
  apiClient.post<CardOperation>(`/cards/operations/${operation.operation_id}/cancel`).then(r => r.data);
export const getCardOperation = (operationId: string) =>
  apiClient.get<CardOperation>(`/cards/operations/${operationId}`).then(r => r.data);
export const listCardTransactions = (cardId: string) =>
  apiClient.get<CardAuthorization[]>(`/cards/${cardId}/transactions`).then(r => r.data);
export const simulateCardPurchase = (cardId: string, payload: {
  operation_id: string; amount: string; merchant: string; channel: CardTransactionChannel;
}) => apiClient.post<{ authorization: CardAuthorization; card: BankCard }>(`/cards/${cardId}/transactions`, payload).then(r => r.data);
