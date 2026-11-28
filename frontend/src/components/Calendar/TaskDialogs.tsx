import { useRef, useState, type FormEvent } from 'react';
import Modal from '../Modal';
import * as bank from '../../services/bank';
import { beijingInput, fromBeijingInput } from '../../utils/time';
import { errorMessage, yuanText } from './shared';

const future = (input: string) => new Date(fromBeijingInput(input)).getTime() > Date.now();

export interface CustomTaskDraft { taskId?: string; description: string; scheduledAt: string; lockAmount: string; lockAccount: string }

/** 新建或修改自定义定时任务。锁定资金只能在新建时设置，修改不改变锁定。 */
export function CustomTaskDialog({ draft, accounts, onClose, onSaved, onGoTransfer }: {
  draft: CustomTaskDraft; accounts: bank.Account[];
  onClose: () => void; onSaved: (message: string, day: string, fundsChanged: boolean) => void; onGoTransfer: () => void;
}) {
  const editing = !!draft.taskId;
  const lockable = accounts.filter(a => ['savings', 'checking'].includes(a.account_type));
  const [description, setDescription] = useState(draft.description);
  const [scheduledAt, setScheduledAt] = useState(draft.scheduledAt);
  const [lockAmount, setLockAmount] = useState(draft.lockAmount);
  const [lockAccount, setLockAccount] = useState(draft.lockAccount);
  const lockAccountId = lockAccount || lockable[0]?.account_id || '';
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const saving = useRef(false);
  const pendingCreate = useRef<{ key: string; requestId: string } | null>(null);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (saving.current) return;
    setError('');
    const taskDescription = description.trim();
    if (!taskDescription) return setError('请填写任务描述');
    if (!scheduledAt) return setError('请输入执行时间');
    const lock = !editing && lockAmount.trim() ? { amount: lockAmount.trim(), account_id: lockAccountId } : undefined;
    if (lock && !(Number(lock.amount) > 0)) return setError('锁定金额必须大于 0');
    const key = JSON.stringify([taskDescription, scheduledAt, lock ? Number(lock.amount) : null, lock?.account_id]);
    const retry = pendingCreate.current?.key === key ? pendingCreate.current : null;
    if (!retry && !future(scheduledAt)) return setError('执行时间必须晚于当前时间');

    saving.current = true;
    setBusy(true);
    try {
      const instant = fromBeijingInput(scheduledAt);
      if (draft.taskId) await bank.updateScheduledTask(draft.taskId, taskDescription, instant);
      else {
        pendingCreate.current = retry ?? { key, requestId: crypto.randomUUID() };
        await bank.createScheduledTask(taskDescription, instant, pendingCreate.current.requestId, lock);
        pendingCreate.current = null;
      }
      const savedMessage = editing ? '定时任务已修改'
        : retry ? '已找到原定时任务，请在日历核对当前状态。'
        : lock ? '定时任务已添加，资金已从活期锁定；到时间后可点击“开始执行”。'
        : '定时任务已添加，到时间后可点击“开始执行”。';
      onSaved(savedMessage, scheduledAt.slice(0, 10), !!lock);
    } catch (error) {
      const statusCode = (error as { response?: { status: number } })?.response?.status;
      if (pendingCreate.current && (!statusCode || statusCode === 408 || statusCode >= 500)) {
        setError('暂时无法核对保存结果。保留当前输入，再点“保存任务”可核对原任务。');
      } else {
        pendingCreate.current = null;
        setError(errorMessage(error, '操作失败，请刷新后重试'));
      }
    } finally {
      saving.current = false;
      setBusy(false);
    }
  };
  return <Modal scope="third-party" className="calendar-modal" role="dialog" aria-modal="true" aria-labelledby="calendar-task-title"
    onDismiss={onClose} dismissDisabled={busy} dismissLabel="关闭定时任务窗口">
    <section className="card"><div className="calendar-toolbar"><h2 id="calendar-task-title">{editing ? '修改定时任务' : '添加定时任务'}</h2></div>
      <form onSubmit={e => void save(e)}>
        <label>任务描述<textarea autoFocus rows={3} maxLength={2000} required value={description} placeholder="例如：查询本月支出并帮我制定预算"
          onChange={e => setDescription(e.target.value)} /></label>
        <label>执行时间<input type="datetime-local" required value={scheduledAt} min={pendingCreate.current ? undefined : beijingInput(new Date(Date.now() + 60_000))}
          onChange={e => setScheduledAt(e.target.value)} /></label>
        {!editing && <fieldset className="calendar-lock"><legend>锁定活期资金（可选）</legend>
          <label>锁定金额（元）<input type="number" min="0.01" step="0.01" value={lockAmount} placeholder="不锁定可留空"
            onChange={e => setLockAmount(e.target.value)} /></label>
          <label>从账户<select value={lockAccountId} onChange={e => setLockAccount(e.target.value)} disabled={!lockable.length}>
            {lockable.map(a => <option key={a.account_id} value={a.account_id}>{a.card_number}{typeof a.available_fen === 'number' ? ` · 可用 ${yuanText(a.available_fen)}` : ''}</option>)}</select></label>
          <small>保存后即锁定，可用余额须足够。只有本任务可使用这笔资金；完成或取消时，剩余部分退回活期。</small></fieldset>}
        <p className="hint">按 Asia/Shanghai 保存。到时间后在日历中点击“开始执行”，NOVA 会按描述办理。{editing ? '已锁定的资金不会因修改而变化。' : ''}</p>
        {!editing && <p className="hint">需要定时转账？<button type="button" className="calendar-link" onClick={onGoTransfer}>前往转账页设置定时转账</button></p>}
        {error && <p className="error" role="alert">{error}</p>}
        <div className="calendar-actions"><button type="button" className="secondary" disabled={busy} onClick={onClose}>取消</button>
          <button disabled={busy} type="submit">{busy ? '正在保存…' : '保存任务'}</button></div>
      </form>
    </section>
  </Modal>;
}
