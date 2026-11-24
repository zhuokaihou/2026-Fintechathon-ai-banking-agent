import {requestFeedback} from '../utils/requestFeedback';
import {trackCardSave, useTaskField} from './NovaTaskPresentation';
import {useCardAutosave} from './useCardAutosave';
import { useState, type FormEvent } from 'react';
import AddContactForm from './AddContactForm';
import { type NovaCollectionCard as CollectionCard, type NovaTaskSession,
  type NovaCardChanges, changeNovaTaskCard, refreshNovaCollection, sendNovaCollection } from '../services/nova';
import { fenToYuanText, yuanTextToFen } from '../utils/money';

type Props = { card: CollectionCard; session: NovaTaskSession;manual?:boolean;
  onUpdated: (update: Pick<NovaTaskSession, 'session_id' | 'session_version' | 'collection_cards'>) => void;
  onActivity?: () => void; disabled: boolean };

const errorText=requestFeedback;

type Values = { account: string; amount: string; split: boolean; note: string };

/** 收款草稿卡：付款人、账户、金额、方式、备注都来自统一任务卡视图 card.card，本人与 NOVA 改的是同一张卡。
 *  每项改完即写回卡片（下拉框、勾选立即保存；金额与备注在离开输入框或回车时保存），
 *  这样 NOVA 读卡时看到的就是本人卡上的内容；发出申请只按卡上已保存的内容发出。 */
export default function NovaCollectionCard({ card, session, onUpdated, onActivity, disabled }: Props) {
  const view = card.card;
  const fields = view?.fields;
  const payers = view?.options.payers ?? [];
  const selected = payers.filter(item => item.selected).map(item => item.option_id);
  const initial: Values = { account: fields?.receive_account_id ?? '', amount: fenToYuanText(fields?.amount_fen),
    split: !!fields?.split_equally, note: fields?.note ?? '' };
  const [account, setAccount] = useTaskField('account',initial.account);
  const [amount, setAmount] = useTaskField('amount',initial.amount);
  const [split, setSplit] = useTaskField('split',initial.split);
  const [note, setNote] = useTaskField('note',initial.note);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const editor = useCardAutosave<Values, NovaCardChanges>({
    resetKey: card.collection_id, version: view?.version, initial, values: { account, amount, split, note },
    setters: { account: setAccount, amount: setAmount, split: setSplit, note: setNote },
    enabled: !disabled && card.status === 'DRAFT' && !!view,
    build: (next, saved) => {
      const set: Record<string, unknown> = {}, clear: string[] = [];
      if (next.account !== saved.account && next.account) set.receive_account_id = next.account;
      if (next.amount.trim() !== saved.amount) {
        if (!next.amount.trim()) clear.push('amount');
        else {
          const fen = yuanTextToFen(next.amount);
          if (fen === null) return '请填写有效的收款金额（最多两位小数）';
          set.amount_fen = fen;
        }
      }
      if (next.split !== saved.split) set.split_equally = next.split;
      if (next.note.trim() !== saved.note) { if (next.note.trim()) set.note = next.note.trim(); else clear.push('note'); }
      return Object.keys(set).length || clear.length
        ? { ...(Object.keys(set).length ? { set } : {}), ...(clear.length ? { clear } : {}) } : null;
    },
    save: async (changes, version) => {
      const updated = await changeNovaTaskCard(session.session_id, 'collection', card.collection_id, version, changes);
      onUpdated(updated);
      return updated.card?.version;
    },
  });
  const { autosave, persist, saving } = editor;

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
    const version = await persist() ?? view!.version;
    onUpdated(await trackCardSave(changeNovaTaskCard(session.session_id, 'collection', card.collection_id, version,
      checked ? { select: [optionId] } : { deselect: [optionId] })));
  });

  async function submit(event: FormEvent) {
    event.preventDefault();
    await run(async () => {
      const version = await persist() ?? view!.version;
      onUpdated(await sendNovaCollection(session.session_id, card.collection_id, version));
      onActivity?.();
    });
  }

  const cents = yuanTextToFen(amount) ?? 0;
  // AA 均分时本人也算一份：总额 ÷（付款人数 + 1）就是每位付款人应付的金额，与后端规则一致。
  const shares = selected.length + 1;
  const exact = cents > 0 && (!split || (selected.length > 0 && cents % shares === 0));
  const eachFen = !split ? cents : selected.length > 0 && cents % shares === 0 ? cents / shares : null;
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
        <label>收款账户<select value={account} onChange={event => { setAccount(event.target.value); autosave({ account: event.target.value }); }} disabled={busy || disabled}>
          <option value="">请选择银行卡</option>
          {(view?.options.receive_accounts ?? []).map(item => <option key={item.option_id} value={item.option_id}>
            {item.label}
          </option>)}
        </select></label>
        <label>{split ? 'AA 总金额（元，含本人）' : '每人收款金额（元）'}<input required type="number" min="0.01" step="0.01"
          value={amount} onChange={event => setAmount(event.target.value)} onBlur={() => autosave()} disabled={busy || disabled} placeholder="请输入金额" /></label>
        <label className="nova-collection-check"><input type="checkbox" checked={split} disabled={busy || disabled}
          onChange={event => { setSplit(event.target.checked); autosave({ split: event.target.checked }); }} />AA 均分总额（含本人）</label>
        {split && cents > 0 && selected.length > 0 && eachFen !== null &&
          <p className="nova-collection-each">含本人共 {shares} 人均分，每人应付 <strong>¥{(eachFen / 100).toFixed(2)}</strong></p>}
        {!split && cents > 0 && selected.length > 0 &&
          <p className="nova-collection-each">每人应付 <strong>¥{(cents / 100).toFixed(2)}</strong>，共 {selected.length} 人</p>}
        {split && selected.length > 0 && cents > 0 && eachFen === null &&
          <p className="error">总金额含本人共 {shares} 人均分后无法精确到分，请调整金额。</p>}
        <label>备注（可选）<input maxLength={256} value={note} onChange={event => setNote(event.target.value)} onBlur={() => autosave()} disabled={busy || disabled} /></label>
        <button type="submit" disabled={!ready || busy || disabled}>{busy ? '正在发出…' : '发出收款申请'}</button>
        {saving && <p className="hint" role="status">正在保存到卡片…</p>}
      </form>
      {unknownNames.map(name => <section className="nova-collection-contact" key={name}>
        <h4>添加联系人：{name}</h4>
        <p className="hint">请填写完整手机号或银行卡号；备注名可选。添加后会自动勾选此人。</p>
        <AddContactForm initialName={name} onAdded={refresh} />
      </section>)}
    </>}
    {(error || editor.error) && <p className="error" role="alert">{error || editor.error}</p>}
  </article>;
}
