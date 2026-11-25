import {requestFeedback} from '../utils/requestFeedback';
import { useState, type FormEvent } from 'react';
import { useCardAutosave } from './useCardAutosave';
import { changeNovaTaskCard, type NovaCardChanges, confirmNovaCalendarTask, dismissNovaCalendarTask, type NovaCalendarCardView, type NovaChatCalendarTask } from '../services/nova';
import { useTaskField } from './NovaTaskPresentation';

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
  const [values, setValues] = useTaskField<Record<string, string>>('calendarFields', saved);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const action = card?.fields.action ?? task.action ?? 'add';
  const done = (card?.status ?? task.status) === 'COMPLETED';
  const targets = card?.options.targets ?? task.targets ?? [];
  const missing = action === 'add' && (!values.title?.trim() || !values.start_date || !values.start_time);
  const shown = Object.keys(labels).filter(key => action === 'add' || saved[key] || values[key]);

  /** 字段改完即写回卡片：文本离开输入框时、日期与时间变化时保存；清空的字段从卡上移除。 */
  const editor = useCardAutosave<Record<string, string>, NovaCardChanges>({
    resetKey: task.entry_id, version: card?.version, initial: saved, values,
    setters: Object.fromEntries(Object.keys(labels).map(key => [key, (value: string) =>
      setValues(previous => ({ ...previous, [key]: value }))])),
    enabled: !disabled && !done && !!card && action !== 'delete',
    build: (next, before) => {
      const set: Record<string, string> = {}, clear: string[] = [];
      for (const key of Object.keys(labels)) {
        const value = key === 'title' ? (next[key] ?? '').trim() : next[key] ?? '';
        if (value === (before[key] ?? '')) continue;
        if (value) set[key] = value; else clear.push(key);
      }
      return Object.keys(set).length || clear.length
        ? { ...(Object.keys(set).length ? { set } : {}), ...(clear.length ? { clear } : {}) } : null;
    },
    save: async (changes, version) => {
      const result = await changeNovaTaskCard(sessionId, 'calendar', task.entry_id, version, changes);
      onUpdated(result.calendar_tasks ?? []);
      return result.card?.version;
    },
  });
  const saveEdits = async () => await editor.persist() ?? card?.version ?? 0;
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
  const edit = (key: string, value: string) => {
    setValues(previous => ({ ...previous, [key]: value }));
    // 日期、时间一次选定即保存；文本在离开输入框时保存。
    if (key.endsWith('_date') || key.endsWith('_time')) editor.autosave({ [key]: value });
  };
  return <article className="card nova-transfer-card nova-calendar-card" aria-label="日程操作">
    <div className="nova-transfer-card-head"><div>
      <strong>{actions[action]}日程</strong>
      <small>{done ? `已${actions[action]} ${card?.result?.length ?? task.result?.length ?? targets.length} 项` :
        card?.missing_fields.length ? `还需填写：${card.missing_fields.join('、')}` : '待你核对并确认执行'}</small>
    </div></div>
    {action !== 'add' && targets.length > 0 && <section className="confirmation-summary confirmation-panel" aria-label={`拟${actions[action]}的日程`}>
      <ConfirmationFields fields={targets.map(item => ({
        key: item.event_id, label: item.title, wide: true,
        value: <>{new Date(item.starts_at_local).toLocaleString('zh-CN')}{item.recurring ? '（整个系列）' : ''}</>,
      }))} />
    </section>}
    {!done && <form className="nova-collection-form" onSubmit={event => void confirm(event)}>
      {action !== 'delete' && shown.map(key =>
        <label key={key}>{labels[key]}
          {key === 'description' ? <textarea rows={2} maxLength={2000} value={values[key] ?? ''} disabled={busy || disabled} onChange={event => edit(key, event.target.value)} onBlur={() => editor.autosave()} /> :
            <input type={key.endsWith('_date') ? 'date' : key.endsWith('_time') ? 'time' : 'text'}
              required={action === 'add' && ['title', 'start_date', 'start_time'].includes(key)}
              maxLength={key === 'title' ? 200 : key === 'location' ? 500 : undefined}
              value={values[key] ?? ''} disabled={busy || disabled} onChange={event => edit(key, event.target.value)}
              onBlur={() => { if (!key.endsWith('_date') && !key.endsWith('_time')) editor.autosave(); }} />}
        </label>)}
      <div className="nova-transfer-actions">
        <button type="button" className="secondary" disabled={busy || disabled} onClick={() => void dismiss()}>取消任务</button>
        <button type="submit" disabled={busy || disabled || Boolean(missing) || !card}>{busy ? '正在处理…' : `确认${actions[action]}${targets.length ? ` ${targets.length} 项` : ''}`}</button>
      </div>
    </form>}
    {editor.saving && <p className="hint" role="status">正在保存到卡片…</p>}
    {(error || editor.error) && <p className="error" role="alert">{error || editor.error}</p>}
  </article>;
}
import { ConfirmationFields } from './ConfirmationSummary';
