import type {TaskSnapshot} from '../services/bank';
import {formatYuan} from '../utils/money';
import {beijingTime} from '../utils/time';

function tail(masked?: string | null) {
  return masked?.match(/(\d{4})\s*$/)?.[1];
}

export default function NovaTransferReview({task}: {task:TaskSnapshot}) {
  const card = task.confirmation_card;
  if (!card) return null;
  const payer = tail(card.payer_card_masked);
  const recipient = card.recipient_name || '收款人';
  const destination = tail(card.recipient_card_masked || card.recipient_phone_masked);
  const scheduledAt = task.scheduled_at || card.scheduled_at;
  const needsCode = task.allowed_actions.includes('verify') ||
    (task.allowed_actions.includes('confirm') && card.risk_level?.toLowerCase() === 'red');
  return <section className="nova-wire-review" aria-label="转账信息">
    <div className="nova-wire-amount"><span>转账金额（人民币）</span><strong>{formatYuan(card.amount)}</strong></div>
    <div className="nova-wire-route">
      <div className="nova-wire-party"><i className="nova-wire-bank-icon" aria-hidden="true"/>
        <strong>{payer ? '尾号 '+payer : '付款账户'}</strong><small>{payer ? '付款账户' : '账号未展示'}</small></div>
      <div className="nova-wire-direction"><i aria-hidden="true"/>{scheduledAt ? '定时转账' : '立即转账'}</div>
      <div className="nova-wire-party"><i className="nova-wire-avatar" aria-hidden="true">{Array.from(recipient)[0]}</i>
        <strong>{recipient}</strong><small>{destination ? (card.recipient_card_masked ? '银行卡尾号 ' : '手机号尾号 ')+destination : '收款账户'}</small></div>
    </div>
    <dl className="nova-wire-facts">
      {scheduledAt && <div><dt>执行时间（北京时间）</dt><dd>{beijingTime(scheduledAt)}</dd></div>}
      <div><dt>转账备注</dt><dd>{card.note || '未填写'}</dd></div>
      {needsCode && <div><dt>身份验证</dt><dd>本笔需要验证码</dd></div>}
    </dl>
  </section>;
}
