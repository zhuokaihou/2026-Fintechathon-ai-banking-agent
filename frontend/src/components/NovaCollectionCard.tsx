import {requestFeedback} from '../utils/requestFeedback';
import {useTaskField} from './NovaTaskPresentation';
import { useEffect, useState, type FormEvent } from 'react';
import AddContactForm from './AddContactForm';
import { type NovaCollectionCard as CollectionCard, type NovaTaskSession,
  changeNovaTaskCard, refreshNovaCollection, sendNovaCollection } from '../services/nova';
import { fenToYuanText, yuanTextToFen } from '../utils/money';

type Props = { card: CollectionCard; session: NovaTaskSession;manual?:boolean;
  onUpdated: (update: Pick<NovaTaskSession, 'session_id' | 'session_version' | 'collection_cards'>) => void;
  onActivity?: () => void; disabled: boolean };

const errorText=requestFeedback;

/** 收款草稿卡：付款人、账户、金额、方式、备注都来自统一任务卡视图 card.card，本人与 NOVA 改的是同一张卡。
 *  勾选付款人立即写入卡片；发出申请时先保存其余改动，再按卡上内容发出。 */
export default function NovaCollectionCard({ card, session, onUpdated, onActivity, disabled }: Props) {
  const view = card.card;
  const fields = view?.fields;
  const payers = view?.options.payers ?? [];
  const selected = payers.filter(item => item.selected).map(item => item.option_id);
  const initial = { account: fields?.receive_account_id ?? '', amount: fenToYuanText(fields?.amount_fen),
    split: !!fields?.split_equally, note: fields?.note ?? '' };
  const [account, setAccount] = useTaskField('account',initial.account);
  const [amount, setAmount] = useTaskField('amount',initial.amount);
  const [split, setSplit] = useTaskField('split',initial.split);
  const [note, setNote] = useTaskField('note',initial.note);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  // 卡片版本变化（本人或 NOVA 修改后）时，表单回到卡上的最新内容。
  useEffect(() => {
    setAccount(initial.account); setAmount(initial.amount); setSplit(initial.split); setNote(initial.note);
  }, [card.collection_id, view?.version]);

  async function refresh() {
    onUpdated(await refreshNovaCollection(session.session_id, card.collection_id));
  }

  async function run(step: () => Promise<void>) {
    if (busy || disabled || card.status !== 'DRAFT' || !view) return;
    setBusy(true); setError('');
    try { await step(); } catch (cause) { setError(errorText(cause)); }
    finally { setBusy(false); }
  }
  /** 勾选与取消勾选与 NOVA 的 select/deselect 是同一个卡片操作。 */
  const toggle = (optionId: string, checked: boolean) => run(async () => {
    onUpdated(await changeNovaTaskCard(session.session_id, 'collection', card.collection_id, view!.version,
      checked ? { select: [optionId] } : { deselect: [optionId] }));
  });

  async function submit(event: FormEvent) {
    event.preventDefault();
    await run(async () => {
      let version = view!.version;
      const set: Record<string, unknown> = {}, clear: string[] = [];
      if (account !== initial.account && account) set.receive_account_id = account;
      if (amount.trim() !== initial.amount) {
        const fen = yuanTextToFen(amount);
        if (fen === null) throw new Error('请填写有效的收款金额（最多两位小数）');
        set.amount_fen = fen;
      }
      if (split !== initial.split) set.split_equally = split;
      if (note.trim() !== initial.note) { if (note.trim()) set.note = note.trim(); else clear.push('note'); }
      if (Object.keys(set).length || clear.length) {
        const saved = await changeNovaTaskCard(session.session_id, 'collection', card.collection_id, version,
          { ...(Object.keys(set).length ? { set } : {}), ...(clear.length ? { clear } : {}) });
        onUpdated(saved);
        version = saved.card?.version ?? version;
      }
      onUpdated(await sendNovaCollection(session.session_id, card.collection_id, version));
      onActivity?.();
    });
  }

  const cents = yuanTextToFen(amount) ?? 0;
  const exact = cents > 0 && (!split || (selected.length > 0 && cents % selected.length === 0));
  const unresolvedNames = view?.ambiguous_names ?? [];
  const unknownNames = view?.unknown_names ?? card.unknown_names;
  const ready = card.status === 'DRAFT' && selected.length > 0 && !!account && exact &&
    unknownNames.length === 0 && unresolvedNames.length === 0;

  return <article className="card nova-transfer-card nova-collection-card" aria-label="收款申请草稿">
    <div className="nova-transfer-card-head"><div><strong>收款申请</strong>
      <small>{card.status === 'SENT' ? '申请已发出，请在收款申请列表核对状态' :
        card.status === 'CANCELLED' ? '草稿已撤销 · 未发出申请' : '草稿 · 尚未向对方发出申请'}</small></div></div>
    {card.status === 'SENT' ? <p>已向 {view?.fields.selected_payer_count ?? card.selected_payer_user_ids.length} 位联系人发出收款申请。发出申请不代表已经到账。</p> :
      card.status === 'CANCELLED' ? <p>这张收款草稿已撤销，不能再发出申请。</p> : <>
      <form className="nova-collection-form" onSubmit={event => void submit(event)}>
        <fieldset disabled={busy || disabled}><legend>向谁收款（已保存联系人，可多选）</legend>
          {payers.length === 0 && <p className="hint">暂无可用的已保存联系人</p>}
          {payers.map(person => <label key={person.option_id} className="check-option">
            <input type="checkbox" checked={person.selected} onChange={event => void toggle(person.option_id, event.target.checked)} />
            {person.label}{person.nickname ? `（${person.name}）` : ''}
          </label>)}
        </fieldset>
        {unresolvedNames.length > 0 && <p className="hint">同名联系人需先明确勾选其中一位：{unresolvedNames.join('、')}</p>}
        <label>收款账户<select value={account} onChange={event => setAccount(event.target.value)} disabled={busy || disabled}>
          <option value="">请选择银行卡</option>
          {(view?.options.receive_accounts ?? []).map(item => <option key={item.option_id} value={item.option_id}>
            {item.label}
          </option>)}
        </select></label>
        <label>{split ? 'AA 总金额（元）' : '每人收款金额（元）'}<input required type="number" min="0.01" step="0.01"
          value={amount} onChange={event => setAmount(event.target.value)} disabled={busy || disabled} placeholder="请输入金额" /></label>
        <label className="nova-collection-check"><input type="checkbox" checked={split} disabled={busy || disabled}
          onChange={event => setSplit(event.target.checked)} />AA 均分总额</label>
        {split && selected.length > 0 && cents > 0 && cents % selected.length !== 0 &&
          <p className="error">总金额无法精确均分到分，请调整金额。</p>}
        <label>备注（可选）<input maxLength={256} value={note} onChange={event => setNote(event.target.value)} disabled={busy || disabled} /></label>
        <button type="submit" disabled={!ready || busy || disabled}>{busy ? '正在发出…' : '发出收款申请'}</button>
      </form>
      {unknownNames.map(name => <section className="nova-collection-contact" key={name}>
        <h4>添加联系人：{name}</h4>
        <p className="hint">请填写完整手机号或银行卡号；备注名可选。添加后会自动勾选此人。</p>
        <AddContactForm initialName={name} onAdded={refresh} />
      </section>)}
    </>}
    {error && <p className="error" role="alert">{error}</p>}
  </article>;
}
