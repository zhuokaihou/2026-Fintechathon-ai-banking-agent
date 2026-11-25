import { requestFeedback } from '../utils/requestFeedback';
import { useState, type FormEvent } from 'react';
import { useCardAutosave } from './useCardAutosave';
import { trackCardSave, useTaskCompletion, useTaskField } from './NovaTaskPresentation';
import {
  cancelNovaTaskCard, changeNovaTaskCard, CONTACTS_CHANGED_EVENT, type NovaCardChanges, type NovaChatContactTask,
} from '../services/nova';

const PHONE = /^1[3-9]\d{9}$/;
const CARD = /^\d{16}$/;
type Values = { name: string; nickname: string; target_name: string; phone: string; card_number: string };

/** 联系人卡：新增联系人、修改备注、删除联系人。卡上字段只来自统一卡片视图，本人与 NOVA 写的是同一张卡；
 *  号码只显示尾号，本人重新输入完整号码才会覆盖。保存与删除只在本人点击确认后生效。 */
export default function NovaContactCard({ task, sessionId, disabled, onUpdated, onActivity }: {
  task: NovaChatContactTask; sessionId: string; disabled: boolean;
  onUpdated: (tasks: NovaChatContactTask[]) => void; onActivity?: () => void;
}) {
  const finishTask = useTaskCompletion();
  const card = task.card;
  const action = card.action;
  const done = card.status !== 'DRAFT';
  const saved: Values = { name: card.fields.name ?? '', nickname: card.fields.nickname ?? '',
    target_name: card.fields.target_name ?? '', phone: '', card_number: '' };
  const [values, setValues] = useTaskField<Values>('contactFields', saved);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const off = busy || disabled || done;

  const apply = async (changes: NovaCardChanges, version = card.version) => {
    const result = await trackCardSave(changeNovaTaskCard(sessionId, 'contact', task.entry_id, version, changes));
    onUpdated(result.contact_tasks ?? []);
    return result.card?.version;
  };
  /** 文本离开输入框时写回；号码只在输入完整、格式正确时写回，未输完的号码不保存。 */
  const editor = useCardAutosave<Values, NovaCardChanges>({
    resetKey: task.entry_id, version: card.version, initial: saved, values,
    setters: { name: v => setValues(p => ({ ...p, name: v })), nickname: v => setValues(p => ({ ...p, nickname: v })),
      target_name: v => setValues(p => ({ ...p, target_name: v })), phone: v => setValues(p => ({ ...p, phone: v })),
      card_number: v => setValues(p => ({ ...p, card_number: v })) },
    enabled: !off,
    build: (next, before) => {
      const set: Record<string, string> = {}, clear: string[] = [];
      for (const key of ['name', 'nickname', 'target_name'] as const) {
        const value = next[key].trim();
        if (value === before[key]) continue;
        if (value) set[key] = value; else if (key !== 'target_name') clear.push(key);
      }
      const phone = next.phone.replace(/\D/g, ''), cardNumber = next.card_number.replace(/\s/g, '');
      if (phone && !PHONE.test(phone)) return '请输入完整的 11 位手机号';
      if (cardNumber && !CARD.test(cardNumber)) return '请输入完整的 16 位银行卡号';
      if (phone) set.phone = phone;
      if (cardNumber) set.card_number = cardNumber;
      return Object.keys(set).length || clear.length
        ? { ...(Object.keys(set).length ? { set } : {}), ...(clear.length ? { clear } : {}) } : null;
    },
    save: apply,
  });

  const act = async (step: () => Promise<void>) => {
    if (off) return;
    setBusy(true); setError('');
    try { await step(); } catch (cause) { setError(requestFeedback(cause)); } finally { setBusy(false); }
  };
  const toggle = (optionId: string, selected: boolean) => act(async () => {
    await apply(selected ? { deselect: [optionId] } : { select: [optionId] });
  });
  const clearNickname = () => act(async () => { await apply({ clear: ['nickname'] }); setValues(p => ({ ...p, nickname: '' })); });
  async function confirm(event: FormEvent) {
    event.preventDefault();
    await act(async () => {
      const version = await editor.persist() ?? card.version;
      await apply({ confirm: true }, version);
      setValues(p => ({ ...p, phone: '', card_number: '' }));
      window.dispatchEvent(new Event(CONTACTS_CHANGED_EVENT));
      finishTask?.();
      onActivity?.();
    });
  }
  const dismiss = () => act(async () => {
    onUpdated((await cancelNovaTaskCard(sessionId, 'contact', task.entry_id, card.version)).contact_tasks ?? []);
  });

  const field = (key: 'name' | 'nickname' | 'target_name', label: string, placeholder = '') =>
    <label>{label}<input value={values[key]} disabled={off} maxLength={64} placeholder={placeholder}
      onChange={e => setValues(p => ({ ...p, [key]: e.target.value }))} onBlur={() => editor.autosave()}
      onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); editor.autosave(); } }} /></label>;
  const number = (key: 'phone' | 'card_number', label: string, masked: string | null, hint: string) =>
    <label>{label}<input inputMode="numeric" value={values[key]} disabled={off}
      placeholder={masked ? `已填写 ${masked}，输入完整号码可更换` : hint}
      onChange={e => setValues(p => ({ ...p, [key]: e.target.value }))} onBlur={() => editor.autosave()} /></label>;

  const contacts = card.options.contacts;
  const result = card.result;
  return <article className="card nova-transfer-card nova-contact-card" aria-label={card.action_label}>
    <div className="nova-transfer-card-head"><div>
      <strong>{card.action_label}{action === 'add' && card.fields.name ? ` · ${card.fields.name}` : ''}</strong>
      <small>{card.status === 'COMPLETED' ? '已完成' : card.status === 'CANCELLED' ? '已关闭 · 联系人未变' : '尚未生效 · 需本人确认'}</small>
    </div></div>

    {result ? <ul className="history">{result.contacts.map(item => <li key={item.contact_id}>
      <span>{result.done === 'deleted' ? '已删除' : result.done === 'renamed' ? '备注已更新' : '已保存'}</span>
      <span>{item.nickname ? `${item.nickname}（${item.name}）` : item.name}</span>
    </li>)}</ul> : <form className="nova-collection-form" onSubmit={event => void confirm(event)}>
      {card.missing_fields.length > 0 && <p className="hint">还需：{card.missing_fields.join('、')}</p>}
      {action === 'add' ? <>
        {field('name', '联系人姓名', '须与对方银行户名一致')}
        {number('phone', '手机号', card.fields.phone_masked, '完整 11 位手机号')}
        {number('card_number', '银行卡号（可选）', card.fields.card_masked, '或填写完整 16 位银行卡号')}
        {field('nickname', '备注名（可选）', '只对你可见')}
      </> : <>
        {field('target_name', '按姓名或备注查找', '例如 李四 或 老四')}
        <fieldset className="nova-contact-options" disabled={off}>
          <legend>{action === 'rename' ? '选择要修改备注的联系人（单选）' : '勾选要删除的联系人'}</legend>
          {contacts.length === 0 && <p className="hint">没有已保存的联系人</p>}
          {contacts.map(item => <label key={item.option_id} className="payer-option">
            <input type={action === 'rename' ? 'radio' : 'checkbox'} name={`contact-${task.entry_id}`} checked={item.selected}
              onChange={() => void toggle(item.option_id, item.selected)} />
            <span>{item.label}</span>
          </label>)}
        </fieldset>
        {action === 'rename' && <>
          {field('nickname', '新的备注名', card.fields.clear_nickname ? '将清除备注' : '')}
          <button type="button" className="secondary" disabled={off || card.fields.clear_nickname} onClick={() => void clearNickname()}>
            {card.fields.clear_nickname ? '保存后将清除备注' : '改为清除备注'}</button>
        </>}
        {action === 'delete' && <p className="hint">删除联系人不影响历史交易流水。</p>}
      </>}
      {card.notice && <p className="nova-contact-notice" role="status">{card.notice}</p>}
      {(editor.error || error) && <p className="error" role="alert">{editor.error || error}</p>}
      <div className="nova-transfer-actions">
        <button type="button" className="secondary" disabled={off} onClick={() => void dismiss()}>取消任务</button>
        <button type="submit" className={action === 'delete' ? 'danger' : undefined} disabled={off}>
          {busy ? '正在处理…' : card.confirm_label}</button>
      </div>
    </form>}
  </article>;
}
