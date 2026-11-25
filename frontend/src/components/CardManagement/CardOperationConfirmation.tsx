import type { CardChange, CardOperation } from '../../services/bank';
import { formatFen } from '../../utils/money';
import { beijingTime } from '../../utils/time';
import { ConfirmationFields, ConfirmationHeading } from '../ConfirmationSummary';
import { STATUS_LABELS } from './cardActions';

function changeValue(change: CardChange, value: CardChange['before']) {
  if (value == null) return '无';
  if (typeof value === 'boolean') return value ? '开启' : '关闭';
  if (change.unit === 'fen' && typeof value === 'number') return formatFen(value);
  return STATUS_LABELS[String(value)] ?? String(value);
}

export default function CardOperationConfirmation({ operation, title, cardNumber }: {
  operation: CardOperation;
  title: string;
  cardNumber?: string;
}) {
  const pending = operation.allowed_actions.length > 0;
  return <section className="confirmation-summary confirmation-panel" aria-label="银行卡操作核对">
    <ConfirmationHeading title={title} label={cardNumber} />
    {operation.changes.length > 0 && <div className="confirmation-card-changes">
      <ConfirmationFields fields={operation.changes.map((change, index) => ({
        key: `${change.field}-${index}`,
        label: change.label,
        value: <><span aria-label="修改前">{changeValue(change, change.before)}</span>
          <span aria-hidden="true">→</span><strong aria-label="修改后">{changeValue(change, change.after)}</strong></>,
      }))} />
    </div>}
    {pending && <p className="confirmation-meta">有效至 {beijingTime(operation.expires_at)}（北京时间）</p>}
    {operation.allowed_actions.includes('confirm') && operation.requires_mfa && <p className="confirmation-meta">确认后需输入验证码。</p>}
    {!operation.allowed_actions.includes('confirm') && <p className="confirmation-meta">{operation.message}</p>}
  </section>;
}
