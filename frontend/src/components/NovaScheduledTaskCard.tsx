import {requestFeedback} from '../utils/requestFeedback';
import { useEffect, useState, type FormEvent } from 'react';
import * as bank from '../services/bank';
import { cancelNovaTaskCard, changeNovaTaskCard, type NovaCardChanges, type NovaChatScheduledTask } from '../services/nova';
import { useCardAutosave } from './useCardAutosave';
import { beijingTime } from '../utils/time';
import { fenToYuanText, yuanTextToFen } from '../utils/money';
import { useTaskField } from './NovaTaskPresentation';

const STATUS: Record<string, string> = {
  SCHEDULED: '等待执行时间', READY: '可以开始', STARTED: '已开始', RUNNING: '进行中', FINISHED: '已完成', CANCELLED: '已取消',
};
const yuan = (fen: number) => `¥${(fen / 100).toFixed(2)}`;
const errorText=requestFeedback;

/** NOVA 的自定义定时任务卡：字段与锁定账户选项都来自统一任务卡视图 task.card，本人与 NOVA 改的是同一张卡。
 *  “保存”与 NOVA 创建走同一个服务端处理器；开始、完成、取消均由本人点击。 */
export default function NovaScheduledTaskCard({ task, sessionId, disabled, onUpdated, onStart, onActivity, onNavigate }: {
  task: NovaChatScheduledTask; sessionId: string; disabled: boolean;
  onUpdated: (tasks: NovaChatScheduledTask[]) => void; onStart: (task: bank.ScheduledTask) => void; onActivity?: () => void;
  onNavigate: (taskId: string) => void;
}) {
  const card = task.card;
  const fields = card?.fields;
  const timeZone = fields?.timezone ?? 'Asia/Shanghai';
  const timeLabel = timeZone === 'Asia/Shanghai' ? '北京时间' : timeZone;
  const initial = {
    description: fields?.description ?? '', day: fields?.run_date ?? '', time: fields?.run_time ?? '',
    lockAmount: fenToYuanText(fields?.lock_amount_fen), lockAccount: fields?.lock_account_id ?? '',
  };
  const [description, setDescription] = useTaskField('description',initial.description);
  const [day, setDay] = useTaskField('day',initial.day);
  const [time, setTime] = useTaskField('start',initial.time);
  const [lockAmount, setLockAmount] = useTaskField('lockAmount',initial.lockAmount);
  const [lockAccount, setLockAccount] = useTaskField('lockAccount',initial.lockAccount);
  const [view, setView] = useState<bank.ScheduledTask | null>(task.task ?? null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(card?.notice ?? task.notice ?? '');
  useEffect(() => { setError(card?.notice ?? ''); }, [card?.version]);
  const lockable = card?.options.lock_accounts ?? [];
  const accountId = lockAccount || lockable[0]?.option_id || '';

  useEffect(() => { setView(task.task ?? null); }, [task.task?.task_id, task.task?.status]);

  const off = busy || disabled;
  /** 字段改完即写回卡片（文本与金额离开输入框时，日期、时间、账户变化时）；“保存定时任务”才按卡上内容创建任务。 */
  const editor = useCardAutosave<typeof initial, NovaCardChanges>({
    resetKey: task.entry_id, version: card?.version, initial, values: { description, day, time, lockAmount, lockAccount },
    setters: { description: setDescription, day: setDay, time: setTime, lockAmount: setLockAmount, lockAccount: setLockAccount },
    enabled: !disabled && !!card && !view,
    build: (next, saved) => {
      const set: Record<string, unknown> = {}, clear: string[] = [];
      if (next.description.trim() !== saved.description && next.description.trim()) set.description = next.description.trim();
      if (next.day !== saved.day && next.day) set.run_date = next.day;
      if (next.time !== saved.time && next.time) set.run_time = next.time;
      if (next.lockAmount.trim() !== saved.lockAmount) {
        if (!next.lockAmount.trim()) clear.push('lock_amount_fen');
        else {
          const fen = yuanTextToFen(next.lockAmount);
          if (fen === null) return '请填写有效的锁定金额（最多两位小数）';
          set.lock_amount_fen = fen;
        }
      }
      const account = next.lockAccount || lockable[0]?.option_id || '';
      if (next.lockAmount.trim() && account && account !== saved.lockAccount) set.lock_account_id = account;
      return Object.keys(set).length || clear.length
        ? { ...(Object.keys(set).length ? { set } : {}), ...(clear.length ? { clear } : {}) } : null;
    },
    save: async (changes, version) => {
      const result = await changeNovaTaskCard(sessionId, 'scheduled', task.entry_id, version, changes);
      onUpdated(result.scheduled_tasks ?? []);
      return result.card?.version;
    },
  });
  const missing = [!description.trim() && '任务内容', !day && '执行日期', !time && '执行时间'].filter(Boolean) as string[];
  const act = async (step: () => Promise<void>) => {
    if (off) return;
    setBusy(true); setError('');
    try { await step(); } catch (err) { setError(errorText(err)); } finally { setBusy(false); }
  };

  /** 先写回尚未保存的改动，再按卡上内容创建任务；创建被拒绝时字段仍保存在卡上，原因显示在卡片提示中。 */
  const save = (event: FormEvent) => {
    event.preventDefault();
    void act(async () => {
      if (missing.length || !card) return;
      const version = await editor.persist() ?? card.version;
      const result = await changeNovaTaskCard(sessionId, 'scheduled', task.entry_id, version, { submit: true } as never);
      onUpdated(result.scheduled_tasks ?? []);
      if (lockAmount.trim()) onActivity?.();
    });
  };
  const start = () => act(async () => {
    const started = await bank.startScheduledTask(view!.task_id);
    setView(started); onStart(started);
  });
  const end = (finished: boolean) => act(async () => {
    setView(finished ? await bank.finishScheduledTask(view!.task_id) : await bank.cancelScheduledTask(view!.task_id));
    onActivity?.();
  });
  const dismiss = () => act(async () => {
    onUpdated((await cancelNovaTaskCard(sessionId, 'scheduled', task.entry_id, card?.version ?? 0)).scheduled_tasks ?? []);
  });

  const lock = view?.lock;
  return <article className="card nova-transfer-card nova-scheduled-card" aria-label="定时任务">
    <div className="nova-transfer-card-head"><div>
      <strong>{view ? '定时任务' : '新建定时任务'}</strong>
      <small>{view ? STATUS[view.status] ?? view.status : missing.length ? `还需填写：${missing.join('、')}` : '信息已齐全，核对后保存'}</small>
    </div></div>

    {view ? <>
      <p>{view.description}</p>
      <ul className="history">
        <li><span>执行时间（北京时间）</span><span>{beijingTime(view.scheduled_at).slice(0, 16)}</span></li>
        {lock && <li><span>锁定资金</span><span>{lock.status === 'HELD'
          ? `${yuan(lock.amount_fen)}${lock.used_fen ? ` · 已用 ${yuan(lock.used_fen)} · 剩余 ${yuan(lock.remaining_fen)}` : ''}`
          : `${yuan(lock.amount_fen)} · 已用 ${yuan(lock.used_fen)} · 已退回 ${yuan(lock.returned_fen)}`}</span></li>}
      </ul>
      {lock?.status === 'HELD' && <p className="hint">锁定的资金在任务结束前不能被其他付款使用；开始后只有本任务在对话中的付款可以使用，完成或取消后剩余部分退回活期。</p>}
      {view.status === 'SCHEDULED' && <p className="hint">到执行时间后，可在这里点击“开始执行”，NOVA 才会按任务内容办理。</p>}
      <div className="nova-transfer-actions">
        {view.can_start && <button type="button" disabled={off} onClick={() => void start()}>开始执行</button>}
        {view.can_resume && <button type="button" disabled={off} onClick={() => void start()}>继续办理</button>}
        {view.can_finish && <button type="button" disabled={off} onClick={() => void end(true)}>完成任务</button>}
        {view.can_cancel && <button type="button" className="secondary" disabled={off} onClick={() => void end(false)}>{lock ? '取消任务并退回资金' : '取消任务'}</button>}
        <button type="button" className="secondary" disabled={off} onClick={() => onNavigate(view.task_id)}>在日历中查看</button>
      </div>
    </> : <form className="nova-collection-form" onSubmit={save}>
      <label>任务内容<textarea rows={2} maxLength={2000} value={description} disabled={off} placeholder="例如：查询本月支出并帮我制定预算" onChange={e => setDescription(e.target.value)} onBlur={() => editor.autosave()} /></label>
      <label>执行日期<input type="date" value={day} disabled={off} onChange={e => { setDay(e.target.value); editor.autosave({ day: e.target.value }); }} /></label>
      <label>执行时间（{timeLabel}）<input type="time" value={time} disabled={off} onChange={e => { setTime(e.target.value); editor.autosave({ time: e.target.value }); }} /></label>
      <label>锁定活期资金（元，可选）<input type="number" min="0.01" step="0.01" value={lockAmount} disabled={off} placeholder="不锁定可留空" onChange={e => setLockAmount(e.target.value)} onBlur={() => editor.autosave()} /></label>
      {lockAmount.trim() && <label>从账户<select value={accountId} disabled={off} onChange={e => { setLockAccount(e.target.value); editor.autosave({ lockAccount: e.target.value }); }}>
        {lockable.map(a => <option key={a.option_id} value={a.option_id}>{a.label}{typeof a.available_fen === 'number' ? ` · 可用 ${yuan(a.available_fen)}` : ''}</option>)}</select></label>}
      <p className="hint">保存时立即锁定资金；可自由支配余额不足则保存失败。</p>
      <div className="nova-transfer-actions">
        <button type="button" className="secondary" disabled={off} onClick={() => void dismiss()}>不创建</button>
        <button type="submit" disabled={off || missing.length > 0}>{busy ? '正在保存…' : '保存定时任务'}</button>
      </div>
    </form>}
    {editor.saving && <p className="hint" role="status">正在保存到卡片…</p>}
    {editor.error && <p className="error" role="alert">{editor.error}</p>}
    {error && <p className={view ? 'error' : 'hint'} role="alert">{error}</p>}
  </article>;
}
