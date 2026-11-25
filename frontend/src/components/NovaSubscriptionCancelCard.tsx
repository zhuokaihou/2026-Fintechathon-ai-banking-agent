import { trackCardSave } from './NovaTaskPresentation';
import {requestFeedback} from '../utils/requestFeedback';
import { useEffect, useState } from 'react';
import * as bank from '../services/bank';
import { cancelNovaTaskCard, changeNovaTaskCard, getNovaTaskSession, type NovaChatSubscriptionTask } from '../services/nova';
import { useTaskCompletion } from './NovaTaskPresentation';
import { beijingTime } from '../utils/time';
import { formatFen } from '../utils/money';
import SubscriptionCancellationConfirmation from './SubscriptionCancellationConfirmation';

const CYCLES: Record<string, string> = { MONTHLY: '每月', YEARLY: '每年', WEEKLY: '每周' };
const errorText=requestFeedback;
const optionAmount = (item: { amount_fen: number; currency: string; billing_cycle: string }) =>
  `${item.currency === 'CNY' ? formatFen(item.amount_fen) : `${(item.amount_fen / 100).toFixed(2)} ${item.currency}`} / ${CYCLES[item.billing_cycle] ?? item.billing_cycle}`;

/** NOVA 发起的取消订阅：本人在聊天中查看银行返回的取消详情并确认；确认凭证不经过 NOVA。 */
export default function NovaSubscriptionCancelCard({ task, sessionId, disabled, onUpdated, onActivity }: {
  task: NovaChatSubscriptionTask; sessionId: string; disabled: boolean;
  onUpdated: (tasks: NovaChatSubscriptionTask[]) => void; onActivity?: () => void;
}) {
  const finishTask = useTaskCompletion();
  const [subscription, setSubscription] = useState<bank.Subscription | null>(task.subscription ?? null);
  const [choice, setChoice] = useState('');
  const [preview, setPreview] = useState<bank.SubscriptionCancellationPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  // 可选订阅来自统一卡片视图，与 NOVA 读到的选项一致。
  const card = task.card;
  const choices = card.options.subscriptions;

  useEffect(() => { setSubscription(task.subscription ?? null); }, [task.subscription?.subscription_id, task.subscription?.status]);

  const act = async (step: () => Promise<void>) => {
    if (busy || disabled) return;
    setBusy(true); setError('');
    try { await step(); } catch (err) { setError(errorText(err)); } finally { setBusy(false); }
  };
  /** 选定即写回卡片，与 NOVA 的 set subscription_id 是同一个操作。 */
  const select = (value = choice) => act(async () => {
    if (!value) return;
    onUpdated((await trackCardSave(changeNovaTaskCard(sessionId, 'subscription', task.entry_id, card.version,
      { set: { subscription_id: value } }))).subscription_tasks ?? []);
  });
  const dismiss = () => act(async () => {
    onUpdated((await cancelNovaTaskCard(sessionId, 'subscription', task.entry_id, card.version)).subscription_tasks ?? []);
  });
  const review = () => act(async () => {
    const result = await bank.previewSubscriptionCancellation(subscription!);
    setPreview(result); setSubscription(result.subscription);
  });
  const confirm = () => act(async () => {
    try {
      const updated = await bank.cancelSubscription(preview!.subscription, preview!.confirmation_token);
      setSubscription(updated); setPreview(null); onActivity?.();
      // 取消已生效：刷新聊天中的任务数据，外层任务卡随之显示为已完成，不再提供“结束任务”。
      if (updated.status === 'CANCELLED') {
        finishTask?.();
        try { onUpdated((await getNovaTaskSession(sessionId)).subscription_tasks ?? []); }
        catch { setError('订阅已取消，但任务卡状态刷新失败；请重新打开对话核对。'); }
      }
    } catch (err) { setPreview(null); throw err; }
  });

  const off = busy || disabled;
  const cancelled = subscription?.status === 'CANCELLED';
  return <article className="card nova-transfer-card nova-subscription-cancel" aria-label="取消订阅任务">
    <div className="nova-transfer-card-head"><div>
      <strong>取消订阅{subscription ? ` · ${subscription.merchant_name}` : ''}</strong>
      <small>{cancelled ? '已取消 · 不再计划模拟扣费' : '尚未取消 · 需本人确认'}</small>
    </div></div>

    {!subscription && <form className="nova-collection-form" onSubmit={event => { event.preventDefault(); void select(); }}>
      <label>选择要取消的订阅<select value={choice} disabled={off} onChange={e => { setChoice(e.target.value); void select(e.target.value); }}>
        <option value="">{choices.length ? '请选择订阅' : '没有生效中的订阅'}</option>
        {choices.map(item => <option key={item.option_id} value={item.option_id}>{item.label} · {optionAmount(item)}</option>)}
      </select></label>
      <div className="nova-transfer-actions">
        <button type="button" className="secondary" disabled={off} onClick={() => void dismiss()}>取消任务</button>
        <button type="submit" disabled={off || !choice}>下一步</button>
      </div>
    </form>}

    {subscription && <>
      {preview ? <SubscriptionCancellationConfirmation subscription={preview.subscription} expiresAt={preview.expires_at} /> : <ul className="history">
        <li><span>商户</span><span>{subscription.merchant_name}</span></li>
        <li><span>周期金额</span><span>{optionAmount(subscription)}</span></li>
        <li><span>扣费账户</span><span>{subscription.debit_account_label}</span></li>
        {cancelled ? <li><span>取消时间（北京时间）</span><span>{subscription.cancelled_at ? beijingTime(subscription.cancelled_at) : '-'}</span></li>
          : <li><span>计划下次扣费（北京时间）</span><span>{beijingTime(subscription.next_charge_at)}</span></li>}
      </ul>}
      {!cancelled && <div className="nova-transfer-actions">
        {!preview && <button type="button" className="secondary" disabled={off} onClick={() => void dismiss()}>取消任务</button>}
        {preview && <><button type="button" className="secondary" disabled={off} onClick={() => setPreview(null)}>返回</button>
          <button type="button" className="secondary" disabled={off} onClick={() => void dismiss()}>取消任务</button></>}
        {!preview ? <button type="button" disabled={off} onClick={() => void review()}>{busy ? '正在读取…' : '查看取消详情'}</button>
          : <button type="button" disabled={off} onClick={() => void confirm()}>{busy ? '正在取消…' : '确认取消订阅'}</button>}
      </div>}
    </>}
    {error && <p className="error" role="alert">{error}</p>}
  </article>;
}
