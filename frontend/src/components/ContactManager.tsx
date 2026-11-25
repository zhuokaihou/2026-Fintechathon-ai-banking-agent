import { useEffect, useState } from 'react';
import * as bank from '../services/bank';
import { CONTACTS_CHANGED_EVENT } from '../services/nova';
import AddContactForm, { type ContactFormValues } from './AddContactForm';
import { useManualPrefill } from '../services/manualPrefill';
import type { NovaChatContactTask } from '../services/nova';
import type { TransferChoice } from './TransferContacts';
import './contactManager.css';

interface Props { userId: string; onChanged: () => Promise<void>; onTransfer: (choice: TransferChoice) => void; }

const errorMessage = (error: unknown) =>
  (error as { response?: { data?: { detail?: { message?: string } } } })?.response?.data?.detail?.message
  || (error instanceof Error ? error.message : '操作失败，请重试');
const numbers = (item: bank.TransferContact) =>
  [item.phone_masked && `手机号 ${item.phone_masked}`, item.card_masked && `银行卡尾号 ${item.card_masked.slice(-4)}`]
    .filter(Boolean).join(' · ');

/** 转账与收款下的独立联系人管理：新增、修改备注、删除，并可直接带入转账表单。 */
export default function ContactManager({ userId, onChanged, onTransfer }: Props) {
  const [contacts, setContacts] = useState<bank.TransferContact[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [query, setQuery] = useState('');
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState('');
  const [nickname, setNickname] = useState('');
  const [deleting, setDeleting] = useState<string[]>([]);
  const [addDraft, setAddDraft] = useState<{ id: string; values: ContactFormValues }>();

  const reload = async () => setContacts(await bank.listContacts());
  useEffect(() => {
    let alive = true;
    setLoading(true);
    bank.listContacts()
      .then(items => { if (alive) { setContacts(items); setError(''); } })
      .catch(cause => { if (alive) setError(errorMessage(cause)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [userId]);
  // NOVA 聊天中的联系人卡保存或删除后，重新读取列表。
  useEffect(() => {
    const refresh = () => { void bank.listContacts().then(setContacts).catch(() => {}); };
    window.addEventListener(CONTACTS_CHANGED_EVENT, refresh);
    return () => window.removeEventListener(CONTACTS_CHANGED_EVENT, refresh);
  }, [userId]);

  useManualPrefill(['contact'], ({key, task, draft, handoff}) => {
    const card = (task as Partial<NovaChatContactTask>).card;
    if (!card) return;
    const values = draft.contactFields as Record<string, string> | undefined;
    const selected = card.fields.selected;
    setEditing(''); setDeleting([]); setAdding(false); setAddDraft(undefined); setError(''); setNotice(''); setQuery('');
    if (card.action === 'add') {
      setAddDraft({ id: key, values: { name: values?.name ?? card.fields.name ?? '', nickname: values?.nickname ?? card.fields.nickname ?? '',
        phone: values?.phone || (typeof handoff?.phone === 'string' ? handoff.phone : ''),
        cardNumber: values?.card_number || (typeof handoff?.card_number === 'string' ? handoff.card_number : '') } });
      setAdding(true);
    } else if (card.action === 'rename' && selected.length === 1) {
      setEditing(selected[0]); setNickname(values?.nickname ?? card.fields.nickname ?? '');
    } else if (card.action === 'delete') {
      setDeleting(selected);
    }
  });

  const run = async (action: () => Promise<void>) => {
    setBusy(true); setError(''); setNotice('');
    try { await action(); } catch (cause) { setError(errorMessage(cause)); }
    finally { setBusy(false); }
  };
  const label = (item: bank.TransferContact) => item.nickname || item.name;
  const saveNickname = (item: bank.TransferContact) => run(async () => {
    await bank.renameContact(item.contact_id, nickname.trim());
    setEditing(''); await reload(); await onChanged();
    setNotice(nickname.trim() ? `已将备注改为“${nickname.trim()}”` : `已清除 ${item.name} 的备注`);
  });
  const remove = (item: bank.TransferContact) => run(async () => {
    await bank.deleteContact(item.contact_id);
    setDeleting(current => current.filter(id => id !== item.contact_id)); await reload(); await onChanged();
    setNotice(`已删除联系人 ${label(item)}，历史交易流水不受影响`);
  });
  const transfer = (item: bank.TransferContact) => run(async () => {
    const [found] = await bank.resolveContact(item.contact_id);
    if (!found) throw new Error('联系人当前没有可用收款账户');
    if (!found.card_number && !found.phone_number) throw new Error('旧联系人号码来源无法确认，请删除后重新添加');
    onTransfer({ name: item.name, cardNumber: found.card_number || null, phoneNumber: found.phone_number || null,
      accountId: found.account_id, cardAccountId: found.card_account_id || null, phoneAccountId: found.phone_account_id || null });
  });

  const keyword = query.trim().toLowerCase();
  const visible = keyword ? contacts.filter(item =>
    [item.name, item.nickname, item.phone_masked, item.card_masked].some(value => value?.toLowerCase().includes(keyword))) : contacts;

  return <div className="contact-manager">
    <div className="contact-manager-head">
      <div><h2>管理联系人</h2><p className="hint">共 {contacts.length} 位联系人。备注名只对你可见，可在转账时直接搜索。</p></div>
      <button type="button" aria-expanded={adding} onClick={() => { setAdding(value => !value); if (adding) setAddDraft(undefined); setNotice(''); }}>{adding ? '收起' : '＋ 新增联系人'}</button>
    </div>
    {adding && <div className="contact-manager-add">
      <AddContactForm key={addDraft?.id} initial={addDraft?.values} onAdded={async () => { await reload(); await onChanged(); setAdding(false); setAddDraft(undefined); setNotice('联系人已添加'); }} />
    </div>}
    {contacts.length > 0 && <label className="contact-manager-search">搜索联系人
      <input type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="姓名、备注或号码尾号" /></label>}
    {notice && <p className="contact-manager-notice" role="status">{notice}</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {loading ? <p className="hint">正在加载联系人…</p>
      : contacts.length === 0 ? <p className="hint">还没有联系人。点击“新增联系人”，填写姓名和手机号或银行卡号即可保存。</p>
      : visible.length === 0 ? <p className="hint">没有匹配“{query.trim()}”的联系人</p>
      : <ul className="contact-manager-list">{visible.map(item => <li key={item.contact_id}>
        <div className="contact-manager-info">
          <strong>{label(item)}</strong>
          <span>{[item.nickname && `姓名 ${item.name}`, numbers(item) || '号码来源待确认', item.bank].filter(Boolean).join(' · ')}</span>
        </div>
        {editing === item.contact_id ? <form className="contact-manager-actions" onSubmit={event => { event.preventDefault(); void saveNickname(item); }}>
          <label>备注名<input autoFocus maxLength={64} value={nickname} onChange={event => setNickname(event.target.value)} placeholder="留空则清除备注" /></label>
          <button type="submit" disabled={busy}>保存</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => setEditing('')}>取消</button>
        </form> : deleting.includes(item.contact_id) ? <div className="contact-manager-actions contact-manager-confirm" role="group" aria-label={`确认删除 ${label(item)}`}>
          <span>确定删除？交易流水会保留。</span>
          <button type="button" className="danger" disabled={busy} onClick={() => void remove(item)}>确认删除</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => setDeleting(current => current.filter(id => id !== item.contact_id))}>取消</button>
        </div> : <div className="contact-manager-actions">
          <button type="button" disabled={busy} onClick={() => void transfer(item)}>转账</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => { setEditing(item.contact_id); setDeleting([]); setNickname(item.nickname || ''); setNotice(''); }}>修改备注</button>
          <button type="button" className="secondary" disabled={busy} onClick={() => { setDeleting([item.contact_id]); setEditing(''); setNotice(''); }}>删除</button>
        </div>}
      </li>)}</ul>}
  </div>;
}
