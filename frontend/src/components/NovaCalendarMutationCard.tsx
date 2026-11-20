import {requestFeedback} from '../utils/requestFeedback';
import { useEffect, useState, type FormEvent } from 'react';
import { changeNovaTaskCard, confirmNovaCalendarTask, dismissNovaCalendarTask, type NovaCalendarCardView, type NovaChatCalendarTask } from '../services/nova';

const labels: Record<string, string> = {
  title: '事件名称', start_date: '开始日期', start_time: '开始时间',
  end_date: '结束日期', end_time: '结束时间', location: '地点', description: '备注',
};
const actions = { add: '添加', modify: '修改', delete: '删除' };
const errorText=requestFeedback;

/** 卡上的日程字段只来自统一任务卡视图 task.card；本人修改与 NOVA 修改写入的是同一张卡。 */
function cardValues(card: NovaCalendarCardView | undefined): Record<string, string> {
  const fields = card?.fields;
  return Object.fromEntries(Object.keys(labels).map(key => [key, (fields?.[key as keyof typeof fields] as string | null) ?? '']));
}

export default function NovaCalendarMutationCard({ task, sessionId, disabled, onUpdated, onActivity }: {
  task: NovaChatCalendarTask; sessionId: string; disabled: boolean;
  onUpdated: (tasks: NovaChatCalendarTask[]) => void; onActivity?: () => void;
}) {
  const card = task.card;
  const saved = cardValues(card);
  const [values, setValues] = useState<Record<string, string>>(saved);
  // 卡片版本变化（本人或 NOVA 修改后）时，表单回到卡上的最新内容。
  useEffect(() => setValues(cardValues(task.card)), [task.entry_id, card?.version]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const action = card?.fields.action ?? task.action ?? 'add';
  const done = (card?.status ?? task.status) === 'COMPLETED';
  const targets = card?.options.targets ?? task.targets ?? [];
  const missing = action === 'add' && (!values.title?.trim() || !values.start_date || !values.start_time);
  const shown = Object.keys(labels).filter(key => action === 'add' || saved[key] || values[key]);
  const dirty = Object.keys(labels).some(key => (values[key] ?? '') !== saved[key]);

  /** 只提交本人改动的字段；清空的字段从卡上移除。 */
  async function saveEdits(): Promise<number> {
    if (!card || !dirty) return card?.version ?? 0;
    const set: Record<string, string> = {}, clear: string[] = [];
    for (const key of Object.keys(labels)) {
      const value = key === 'title' ? values[key].trim() : values[key];
      if (value === saved[key]) continue;
      if (value) set[key] = value; else clear.push(key);
    }
    const result = await changeNovaTaskCard(sessionId, 'calendar', task.entry_id, card.version,
      { ...(Object.keys(set).length ? { set } : {}), ...(clear.length ? { clear } : {}) });
    onUpdated(result.calendar_tasks ?? []);
    return result.card?.version ?? card.version;
  }
  async function confirm(event: FormEvent) {
    event.preventDefault();
    if (busy || disabled || done || missing || !card) return;
    setBusy(true); setError('');
    try {
      const version = await saveEdits();
      onUpdated(await confirmNovaCalendarTask(sessionId, task.entry_id, version));
      onActivity?.();
    } catch (err) { setError(errorText(err)); }
    finally { setBusy(false); }
  }
  async function dismiss() {
    if (busy || disabled || done) return;
    setBusy(true); setError('');
    try { onUpdated(await dismissNovaCalendarTask(sessionId, task.entry_id, card?.version ?? 0)); }
    catch (err) { setError(errorText(err)); }
    finally { setBusy(false); }
  }
  const edit = (key: string, value: string) => setValues(previous => ({ ...previous, [key]: value }));
  return <article className="card nova-transfer-card nova-calendar-card" aria-label="日程操作">
    <div className="nova-transfer-card-head"><div>
      <strong>{actions[action]}日程</strong>
      <small>{done ? `已${actions[action]} ${card?.result?.length ?? task.result?.length ?? targets.length} 项` :
        card?.missing_fields.length ? `还需填写：${card.missing_fields.join('、')}` : '待你核对并确认执行'}</small>
    </div></div>
    {action !== 'add' && <>
      <p className="hint">本次将{actions[action]}以下 {targets.length} 项{targets.some(item => item.recurring) ? '；重复日程会处理整个系列' : ''}：</p>
      <ul className="history">{targets.map(item => <li key={item.event_id}>
        <span>{item.title}</span><span>{new Date(item.starts_at_local).toLocaleString('zh-CN')} {item.recurring ? '（整个系列）' : ''}</span>
      </li>)}</ul>
    </>}
    {!done && <form className="nova-collection-form" onSubmit={event => void confirm(event)}>
      {action !== 'delete' && shown.map(key =>
        <label key={key}>{labels[key]}
          {key === 'description' ? <textarea rows={2} maxLength={2000} value={values[key] ?? ''} disabled={busy || disabled} onChange={event => edit(key, event.target.value)} /> :
            <input type={key.endsWith('_date') ? 'date' : key.endsWith('_time') ? 'time' : 'text'}
              required={action === 'add' && ['title', 'start_date', 'start_time'].includes(key)}
              maxLength={key === 'title' ? 200 : key === 'location' ? 500 : undefined}
              value={values[key] ?? ''} disabled={busy || disabled} onChange={event => edit(key, event.target.value)} />}
        </label>)}
      <div className="nova-transfer-actions">
        <button type="button" className="secondary" disabled={busy || disabled} onClick={() => void dismiss()}>取消任务</button>
        <button type="submit" disabled={busy || disabled || Boolean(missing) || !card}>{busy ? '正在处理…' : `确认${actions[action]}${targets.length ? ` ${targets.length} 项` : ''}`}</button>
      </div>
    </form>}
    {error && <p className="error" role="alert">{error}</p>}
  </article>;
}
