import { trackCardSave } from './NovaTaskPresentation';
import { useState } from 'react';
import * as bank from '../services/bank';
import { cancelNovaTaskCard, changeNovaTaskCard, getNovaTaskSession, NovaPaymentRequestTask, NovaTaskSession } from '../services/nova';
import { beijingTime } from '../utils/time';
import { captureActiveSession } from '../utils/sessionAuthentication';
import TransferConfirmation, { transferReviewStatus } from './TransferConfirmation';
import { SecondFactor } from './SecondFactor';

type Props = {
  task: NovaPaymentRequestTask; sessionId: string;
  disabled: boolean; onUpdated: (session: NovaTaskSession) => void; onActivity?: () => void;
};

function message(error: unknown): string {
  const detail = (error as { response?: { data?: { detail?: string | { message?: string } } } })?.response?.data?.detail;
  return typeof detail === 'string' ? detail : detail?.message ||
    (error instanceof Error ? error.message : '操作失败，请刷新后重试。');
}

/** 收款申请任务卡：勾选与付款账户写入统一卡片（与 NOVA 同一数据源）；取消、支付、拒绝由本人点击后走银行接口。 */
export default function NovaPaymentRequestCard({ task, sessionId, disabled, onUpdated, onActivity }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [paymentTask, setPaymentTask] = useState<bank.TaskSnapshot | null>(null);
  const [paymentRequestId, setPaymentRequestId] = useState<string | null>(null);
  const [factor, setFactor] = useState<bank.SecondFactor | null>(null);
  const [code, setCode] = useState('');
  const card = task.card;
  const payerAccount = card.fields.payer_account_id || '';
  const selectedIds = new Set(card.options.requests.filter(item => item.selected).map(item => item.option_id));
  const pending = task.requests.filter(request => request.status === 'PENDING');
  const selectedPending = pending.filter(request => selectedIds.has(request.payment_request_id));
  const actionable = task.action === 'cancel' ? pending : task.requests.filter(request => ['PENDING', 'ACCEPTED'].includes(request.status));

  async function refresh() {
    onUpdated(await getNovaTaskSession(sessionId));
    onActivity?.();
  }

  async function edit(changes: Parameters<typeof changeNovaTaskCard>[4]) {
    if (busy || disabled) return;
    setBusy(true); setError('');
    try { onUpdated(await trackCardSave(changeNovaTaskCard(sessionId, 'payment_request', task.entry_id, card.version, changes))); }
    catch (failure) { setError(message(failure)); await refresh().catch(() => {}); }
    finally { setBusy(false); }
  }

  async function closeCard() {
    if (busy || disabled) return;
    setBusy(true); setError('');
    try { onUpdated(await cancelNovaTaskCard(sessionId, 'payment_request', task.entry_id, card.version)); }
    catch (failure) { setError(message(failure)); }
    finally { setBusy(false); }
  }

  async function act(request: bank.PaymentRequest, action: 'cancel' | 'reject') {
    if (busy || disabled) return;
    setBusy(true); setError(''); setNotice('');
    try {
      if (action === 'cancel') await bank.cancelPaymentRequest(request);
      else await bank.rejectPaymentRequest(request);
      setNotice(action === 'cancel' ? '已取消这笔收款申请。' : '已拒绝这笔收款申请。');
      await refresh();
    } catch (failure) { setError(message(failure)); await refresh().catch(() => {}); }
    finally { setBusy(false); }
  }

  async function cancelAll() {
    if (busy || disabled || selectedPending.length < 1) return;
    const isCurrent = captureActiveSession();
    if (!isCurrent()) return;
    setBusy(true); setError(''); setNotice('');
    try {
      let completed = 0;
      const failures: string[] = [];
      for (const request of selectedPending) {
        if (!isCurrent()) return;
        try { await bank.cancelPaymentRequest(request); completed += 1; }
        catch (failure) { failures.push(`${request.payer_name}：${message(failure)}`); }
      }
      if (!isCurrent()) return;
      setNotice(`已取消 ${completed} 笔收款申请。`);
      if (failures.length) setError(failures.join('；'));
      await refresh().catch(failure => { if (isCurrent()) setError(message(failure)); });
    } finally { setBusy(false); }
  }

  async function prepare(request: bank.PaymentRequest) {
    if (busy || disabled || !payerAccount) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const next = await bank.acceptPaymentRequest(request, payerAccount);
      setPaymentRequestId(request.payment_request_id);
      setPaymentTask(next);
      setNotice(next.phase === 'WAITING_CONFIRMATION' ? '已生成付款计划，请核对收款人和金额后点击确认。' : next.message);
      await refresh();
    } catch (failure) { setError(message(failure)); await refresh().catch(() => {}); }
    finally { setBusy(false); }
  }

  async function advancePayment(action: 'confirm' | 'verify' | 'accept' | 'reconcile') {
    if (!paymentTask || busy || disabled) return;
    const isCurrent = captureActiveSession();
    if (!isCurrent()) return;
    setBusy(true); setError('');
    try {
      const latest = await bank.getTask(paymentTask.task_id);
      if (!isCurrent()) return;
      const changed = latest.state_version !== paymentTask.state_version || latest.plan_version !== paymentTask.plan_version;
      if (!latest.allowed_actions.includes(action) || (action !== 'reconcile' && changed)) {
        setPaymentTask(latest); setNotice(changed ? '付款计划已更新，请重新核对。' : latest.message);
        return;
      }
      let next;
      if (action === 'verify') {
        if (!factor || code.length !== 6) return;
        next = await bank.verifyTask(latest, crypto.randomUUID(), code, factor);
      } else {
        const transition = { confirm: bank.confirmTask, accept: bank.acceptTask, reconcile: bank.reconcileTask };
        next = await transition[action](latest, crypto.randomUUID());
      }
      if (!isCurrent()) return;
      if (action === 'verify') setCode('');
      if ((action === 'confirm' || action === 'verify') && next.allowed_actions.includes('accept')) {
        setPaymentTask(next);
        next = await bank.acceptTask(next, crypto.randomUUID());
      }
      if (!isCurrent()) return;
      setPaymentTask(next); setNotice(next.message);
      await refresh();
    } catch (failure) {
      if (!isCurrent()) return;
      setError(message(failure));
      const latest = await bank.getTask(paymentTask.task_id).catch(() => null);
      if (isCurrent() && latest) {
        setPaymentTask(latest);
        if (!latest.allowed_actions.includes('verify')) setCode('');
        if (latest.phase === 'FINISHED') await refresh().catch(() => {});
      }
    } finally { setBusy(false); }
  }

  async function cancelPaymentPlan() {
    if (!paymentTask || busy || disabled) return;
    const isCurrent = captureActiveSession();
    if (!isCurrent()) return;
    setBusy(true); setError('');
    try {
      const latest = await bank.getTask(paymentTask.task_id);
      if (!isCurrent()) return;
      const next = await bank.cancelTask(latest, crypto.randomUUID());
      if (!isCurrent()) return;
      setPaymentTask(null); setPaymentRequestId(null); setNotice(next.message);
      await refresh();
    } catch (failure) { if (isCurrent()) setError(message(failure)); }
    finally { setBusy(false); }
  }

  return <article className="card nova-transfer-card nova-collection-card" aria-label={task.action === 'cancel' ? '取消收款申请任务' : '处理收到的收款申请'}>
    <div className="nova-transfer-card-head"><strong>{task.action === 'cancel' ? '取消收款申请' : '收到的收款申请'}</strong>
      <small>{actionable.length ? `${actionable.length} 笔待处理` : '处理已结束'}</small></div>
    {task.action === 'cancel' && pending.length > 0 && <button type="button" className="secondary" disabled={disabled || busy || !selectedPending.length}
      onClick={() => void cancelAll()}>取消选中的 {selectedPending.length} 笔申请</button>}
    {task.action === 'respond' && actionable.length > 0 && <label>付款账户<select value={payerAccount} disabled={disabled || busy}
      onChange={event => void edit({ set: { payer_account_id: event.target.value } })}>
        {!payerAccount && <option value="">请选择付款账户</option>}
        {(card.options.payer_accounts ?? []).map(account => <option key={account.option_id} value={account.option_id}>{account.label}</option>)}
      </select></label>}
    <ul className="history">{task.requests.map(request => <li key={request.payment_request_id}>
      {task.action === 'cancel' && request.status === 'PENDING' && <input type="checkbox" aria-label="勾选这笔申请"
        checked={selectedIds.has(request.payment_request_id)} disabled={disabled || busy}
        onChange={event => void edit(event.target.checked ? { select: [request.payment_request_id] } : { deselect: [request.payment_request_id] })} />}
      <span>{task.action === 'cancel' ? `向 ${request.payer_name} 收款` : `${request.requester_name} 向你收款`}
        {request.note && ` · ${request.note}`}<small>{request.status} · {beijingTime(request.created_at)}（北京时间）</small></span>
      <strong>¥{request.amount.toFixed(2)}</strong>
      {task.action === 'cancel' && request.status === 'PENDING' && <button type="button" className="secondary"
        disabled={disabled || busy} onClick={() => void act(request, 'cancel')}>取消这笔</button>}
      {task.action === 'respond' && ['PENDING', 'ACCEPTED'].includes(request.status) && <div className="confirm">
        <button type="button" disabled={disabled || busy || !payerAccount}
          onClick={() => void prepare(request)}>{request.status === 'ACCEPTED' ? '继续付款' : '查看付款计划'}</button>
        {request.status === 'PENDING' && <button type="button" className="secondary" disabled={disabled || busy}
          onClick={() => void act(request, 'reject')}>拒绝</button>}
      </div>}
    </li>)}</ul>
    {paymentTask && paymentRequestId && <section className="confirmation-summary" aria-label="付款计划">
      {transferReviewStatus(paymentTask) && <p className="confirmation-meta">{transferReviewStatus(paymentTask)}</p>}
      <TransferConfirmation task={paymentTask} payment />
      <div className="confirmation-actions">
      {paymentTask.allowed_actions.includes('cancel') && <button type="button" className="secondary" disabled={disabled || busy}
        onClick={() => void cancelPaymentPlan()}>取消付款计划</button>}
      {paymentTask.allowed_actions.includes('reconcile') && <button type="button" className="secondary" disabled={disabled || busy}
        onClick={() => void advancePayment('reconcile')}>核对银行结果</button>}
      {paymentTask.allowed_actions.includes('confirm') && <button type="button" disabled={disabled || busy}
        onClick={() => void advancePayment('confirm')}>确认付款</button>}
      {paymentTask.allowed_actions.includes('accept') && <button type="button" disabled={disabled || busy}
        onClick={() => void advancePayment('accept')}>继续提交付款</button>}
      </div>
      {paymentTask.allowed_actions.includes('verify') && <div className="nova-transfer-verify">
        <SecondFactor purpose="transfer" referenceId={paymentTask.task_id} factor={factor} onChange={setFactor} onCode={setCode} disabled={disabled || busy} />
        <input aria-label="付款验证码" inputMode="numeric" maxLength={6} value={code} disabled={disabled || busy}
          onChange={event => setCode(event.target.value.replace(/\D/g, '').slice(0, 6))} placeholder="6 位验证码" />
        <button type="button" disabled={disabled || busy || code.length !== 6 || !factor} onClick={() => void advancePayment('verify')}>验证并付款</button>
      </div>}
    </section>}
    {card.cancellable && <button type="button" className="secondary" disabled={disabled || busy}
      onClick={() => void closeCard()}>关闭任务卡</button>}
    {notice && <p className="hint" role="status">{notice}</p>}
    {error && <p className="nova-error" role="alert">{error}</p>}
  </article>;
}
