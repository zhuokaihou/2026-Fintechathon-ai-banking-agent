import type { TaskSnapshot } from '../services/bank';
import { beijingTime } from '../utils/time';
import { formatYuan } from '../utils/money';
import { ConfirmationFields, ConfirmationHeading } from './ConfirmationSummary';

export function transferReviewStatus(task?: TaskSnapshot | null): string {
  if (task?.confirmation_card && task.message === '请核对转账信息并确认') return '';
  return task?.message || '';
}

export default function TransferConfirmation({ task, payerTail, payment }: {
  task: TaskSnapshot;
  payerTail?: string;
  payment?: boolean;
}) {
  const card = task.confirmation_card;
  if (!card) return null;
  const scheduledAt = task.scheduled_at ?? card.scheduled_at;
  const requiresVerification = task.allowed_actions.includes('verify') ||
    (task.allowed_actions.includes('confirm') && card.risk_level?.toLowerCase() === 'red');
  return <section className="confirmation-summary confirmation-panel" aria-label={payment ? '付款信息' : '转账信息'}>
    <ConfirmationHeading title={card.recipient_name || '收款方'} label={payment ? '收款方' : '收款人'}
      amount={formatYuan(card.amount)} amountLabel={payment ? '付款金额' : '转账金额'} />
    <ConfirmationFields fields={[
      { label: '付款账户', value: card.payer_card_masked || (payerTail ? `银行卡尾号 ${payerTail}` : '—') },
      { label: '收款账户', value: card.recipient_card_masked || card.recipient_phone_masked || '待核对' },
      ...(scheduledAt ? [{ label: '计划执行时间（北京时间）', value: beijingTime(scheduledAt), wide: true }] : []),
      ...(card.note ? [{ label: '备注', value: card.note, wide: true }] : []),
    ]} />
    {requiresVerification && <p className="confirmation-meta">本笔需要验证码。</p>}
  </section>;
}
