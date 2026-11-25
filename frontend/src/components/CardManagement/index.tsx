import {focusWorkspaceTarget} from '../../utils/workspaceFocus';
import { useEffect, useRef, useState } from 'react';
import * as bank from '../../services/bank';
import { beijingTime } from '../../utils/time';
import { WorkbenchVerification } from '../SecondFactor/VerificationDialog';
import { formatFen } from '../../utils/money';
import { ACTION_HINTS, ACTION_LABELS, CARD_ACTION_OPTIONS, CHANNELS, STATUS_LABELS,
  availableCardActions, initialCardAction } from './cardActions';
import { useManualPrefill } from '../../services/manualPrefill';
import type { NovaChatCardTask } from '../../services/nova';
import CardOperationConfirmation from './CardOperationConfirmation';

const newId = () => crypto.randomUUID?.() ?? `id-${Date.now()}-${Math.random()}`;
const yuan = (fen?: number | null) => fen == null ? '-' : formatFen(fen);
const PURCHASE_CHANNELS: [bank.CardTransactionChannel, string][] = [
  ['pos', '线下刷卡'], ['online', '线上支付'], ['contactless', '免密/闪付'], ['atm', 'ATM取现'], ['overseas', '境外交易'],
];
const cardKind = (card: bank.BankCard) => card.card_type === 'CREDIT' ? '信用卡' : card.is_virtual ? '虚拟借记卡' : '借记卡';
const closed = (card: bank.BankCard) => card.status === 'LOST' || card.status === 'CANCELLED';

type Draft = { action: bank.CardAction; card?: bank.BankCard; actions?: bank.CardAction[] };
type Channels = Record<bank.CardChannelSwitch, boolean>;

export default function CardManagement({ accounts, revision, onActivity, selectedCardId, onSelectCard, pendingOperationId, onPendingHandled }: {
  accounts: bank.Account[]; revision: number; onActivity: () => void;
  selectedCardId?: string; onSelectCard: (id: string | undefined) => void;
  pendingOperationId?: string; onPendingHandled?: () => void;
}) {
  const [cards, setCards] = useState<bank.BankCard[]>([]);
  const [cardsReady, setCardsReady] = useState(false);
  const [handoffTarget, setHandoffTarget] = useState(0);
  const [chooseCard, setChooseCard] = useState<NovaChatCardTask['card']>();
  const [showClosed, setShowClosed] = useState(false);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [accountId, setAccountId] = useState('');
  const [singleLimit, setSingleLimit] = useState('');
  const [dailyLimit, setDailyLimit] = useState('');
  const [creditLimit, setCreditLimit] = useState('');
  const [channels, setChannels] = useState<Channels>({ online_enabled: true, atm_enabled: true, overseas_enabled: false, contactless_enabled: true });
  const [operation, setOperation] = useState<bank.CardOperation | null>(null);
  const [code, setCode] = useState('');
  const [factor, setFactor] = useState<bank.SecondFactor | null>({ method: 'totp' });
  const [purchaseCard, setPurchaseCard] = useState<bank.BankCard | null>(null);
  const [purchase, setPurchase] = useState({ amount: '', merchant: '', channel: 'pos' as bank.CardTransactionChannel });
  const [historyCard, setHistoryCard] = useState<bank.BankCard | null>(null);
  const [history, setHistory] = useState<bank.CardAuthorization[]>([]);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const panel = useRef<HTMLDivElement>(null);

  const eligibleAccounts = accounts.filter(a => ['savings', 'checking'].includes(a.account_type));
  const visibleCards = showClosed ? cards : cards.filter(card => !closed(card));
  const closedCount = cards.length - cards.filter(card => !closed(card)).length;
  const errorText = (err: unknown) => {
    const detail = (err as { response?: { data?: { detail?: string | { message?: string } } } })?.response?.data?.detail;
    if (typeof detail === 'string') return detail;
    if (detail?.message) return detail.message;
    return err instanceof Error ? err.message : '请求失败，请稍后重试';
  };
  const reload = async () => {
    try { const items = await bank.listCards(); setCards(items); setCardsReady(true); if (selectedCardId && !items.some(card => card.card_id === selectedCardId)) onSelectCard(undefined); return items; } catch (err) { setError(errorText(err)); return null; }
  };
  const loadHistory = async (card: bank.BankCard) => {
    try { setHistory(await bank.listCardTransactions(card.card_id)); } catch (err) { setError(errorText(err)); }
  };
  useEffect(() => { reload(); }, [revision]);

  useEffect(() => {
    if (!handoffTarget || !panel.current) return;
    focusWorkspaceTarget(panel.current);
  }, [handoffTarget]);

  // NOVA 只生成预览；在此处由本人核对、确认并完成验证。
  useEffect(() => {
    if (!pendingOperationId) return;
    let cancelled = false;
    (async () => {
      try {
        const [latest, items] = await Promise.all([bank.getCardOperation(pendingOperationId), reload()]);
        if (cancelled) return;
        const card = items?.find(item => item.card_id === latest.card_id);
        if (card) {
          if (closed(card)) setShowClosed(true);
          onSelectCard(card.card_id);
        }
        setDraft({ action: latest.action, card });
        setPurchaseCard(null); setCode(''); setFactor({ method: 'totp' }); setError('');
        if (latest.allowed_actions.length === 0) { setOperation(null); setDraft(null); setStatus(latest.message); }
        else { setOperation(latest); setStatus(''); }
        setHandoffTarget(target => target + 1);
      } catch (err) { if (!cancelled) setError(errorText(err)); }
      finally { if (!cancelled) onPendingHandled?.(); }
    })();
    return () => { cancelled = true; };
  }, [pendingOperationId]);

  const open = (action: bank.CardAction, card?: bank.BankCard) => {
    setChooseCard(undefined);
    setDraft({ action, card }); setOperation(null); setPurchaseCard(null); setCode(''); setFactor({ method: 'totp' }); setStatus(''); setError('');
    setAccountId(eligibleAccounts[0]?.account_id ?? '');
    setSingleLimit(card ? (card.single_txn_limit_fen / 100).toFixed(2) : '');
    setDailyLimit(card ? (card.daily_txn_limit_fen / 100).toFixed(2) : '');
    setCreditLimit(card?.credit_limit_fen != null ? (card.credit_limit_fen / 100).toFixed(2) : '');
    setHandoffTarget(target=>target+1);
    if (card) setChannels({ online_enabled: card.online_enabled, atm_enabled: card.atm_enabled, overseas_enabled: card.overseas_enabled, contactless_enabled: card.contactless_enabled });
  };
  const close = () => { setChooseCard(undefined); setDraft(null); setOperation(null); setCode(''); };
  const fillCardSettings = (values: Record<string, unknown>) => {
    const {single_txn_limit, daily_txn_limit, credit_limit, account_id}=values;
    if(typeof single_txn_limit==='string')setSingleLimit(single_txn_limit);
    if(typeof daily_txn_limit==='string')setDailyLimit(daily_txn_limit);
    if(typeof credit_limit==='string')setCreditLimit(credit_limit);
    if(typeof account_id==='string' && eligibleAccounts.some(account=>account.account_id===account_id))setAccountId(account_id);
    setChannels(current=>{
      const next={...current};
      for(const [key] of CHANNELS)if(typeof values[key]==='boolean')next[key]=values[key] as boolean;
      return next;
    });
  };
  // 人工接管：沿用聊天卡片已填写的内容打开本页原表单；已生成的预览直接在此确认。
  useManualPrefill(['card'], ({ draft: values, task }) => {
    const text = (value: unknown) => typeof value === 'string' ? value : '';
    const pendingOperation = task.operation as bank.CardOperation | null | undefined;
    const card = cards.find(item => item.card_id === (pendingOperation?.card_id || text(values.cardId) || task.card_id));
    const view=(task as Partial<NovaChatCardTask>).card;
    const requested=view?.card_type==='card_operation'?view.fields.tab??task.action
      :view?.card_type==='card_virtual'?'card_apply_virtual':task.action;
    const action = initialCardAction(card, requested as bank.CardAction);
    const targetId = pendingOperation?.card_id || text(values.cardId) || task.card_id;
    if (targetId && !card) {
      setError('找不到这张卡。请刷新卡片后重试。');
      return;
    }
    if (card) {
      if (closed(card)) setShowClosed(true);
      onSelectCard(card.card_id);
    }
    if (pendingOperation?.allowed_actions.length) {
      setDraft({ action: pendingOperation.action, card }); setOperation(pendingOperation); setPurchaseCard(null);
      setCode(''); setFactor({ method: 'totp' }); setError(''); setStatus('');
    } else if (view?.card_type==='card_select') {
      close();setPurchaseCard(null);setChooseCard(view);
    } else {
      const selected=view?.card_type==='card_operation'
        ? view.options.tabs.filter(tab=>tab.pending).map(tab=>tab.option_id) : [];
      if(view?.card_type==='card_operation' && view.fields.status_action && !selected.includes(view.fields.status_action))
        selected.push(view.fields.status_action);
      const chosen=selected.length===1?selected[0]:action;
      open(chosen, card);
      if(selected.length>1)setDraft({action:'card_batch_update',card,actions:selected});
      const saved=view?.fields??{};
      fillCardSettings({...saved,
        single_txn_limit:values.singleLimit??('single_txn_limit' in saved?saved.single_txn_limit:undefined),
        daily_txn_limit:values.dailyLimit??('daily_txn_limit' in saved?saved.daily_txn_limit:undefined),
        credit_limit:values.creditLimit??('credit_limit' in saved?saved.credit_limit:undefined),
        account_id:values.accountId??('account_id' in saved?saved.account_id:undefined),
        ...(values.channels && typeof values.channels==='object'?values.channels:{})});
    }
    setHandoffTarget(target => target + 1);
  }, cardsReady);
  const openPurchase = (card: bank.BankCard) => {
    close(); setStatus(''); setError(''); setPurchaseCard(card); setPurchase({ amount: '', merchant: '', channel: 'pos' });
  };
  const toggleHistory = (card: bank.BankCard) => {
    if (historyCard?.card_id === card.card_id) { setHistoryCard(null); return; }
    setHistoryCard(card); setHistory([]); loadHistory(card);
  };

  const run = async (step: () => Promise<bank.CardOperation>) => {
    if (busy) return;
    setBusy(true); setError('');
    try {
      const result = await step();
      setOperation(result);
      if (result.status === 'COMPLETED') {
        setStatus(result.message); setDraft(null); setOperation(null); setCode('');
        await reload(); onActivity();
      } else if (['CANCELLED', 'EXPIRED', 'FAILED'].includes(result.status)) {
        setStatus(result.message); close();
      }
    } catch (err) {
      setError(errorText(err)); setCode('');
      if (operation) {
        // 授权可能已推进（过期、验证锁定、银行拒绝），以服务端为准；验证码错误时保持原步骤。
        const latest = await bank.getCardOperation(operation.operation_id).catch(() => null);
        if (!latest || latest.allowed_actions.length === 0) { setOperation(null); setDraft(null); }
        else setOperation(latest);
        await reload();
      }
    } finally { setBusy(false); }
  };

  const submitPreview = () => {
    if (!draft) return;
    const payload: bank.CardOperationRequest = { operation_id: newId(), action: draft.action };
    if (draft.action === 'card_apply_virtual') payload.account_id = accountId;
    else payload.card_id = draft.card?.card_id;
    if (draft.action === 'card_set_transaction_limits') { payload.single_txn_limit = singleLimit; payload.daily_txn_limit = dailyLimit; }
    if (draft.action === 'card_adjust_credit_limit') payload.credit_limit = creditLimit;
    if (draft.action === 'card_set_channels') Object.assign(payload, channels);
    if (draft.actions) payload.items=draft.actions.map(action=>({
      action,
      ...(action==='card_set_transaction_limits'?{single_txn_limit:singleLimit,daily_txn_limit:dailyLimit}:{}),
      ...(action==='card_adjust_credit_limit'?{credit_limit:creditLimit}:{}),
      ...(action==='card_set_channels'?channels:{}),
    }));
    run(() => bank.previewCardOperation(payload));
  };

  const submitPurchase = async () => {
    if (!purchaseCard || busy) return;
    setBusy(true); setError(''); setStatus('');
    try {
      const { authorization } = await bank.simulateCardPurchase(purchaseCard.card_id, { operation_id: newId(), ...purchase, merchant: purchase.merchant.trim() });
      setStatus(`${authorization.approved ? '✅' : '⛔'} ${purchase.merchant.trim()} ${yuan(authorization.amount_fen)}：${authorization.message}`);
      await reload();
      if (historyCard?.card_id === purchaseCard.card_id) await loadHistory(purchaseCard);
      if (authorization.approved) onActivity();
    } catch (err) { setError(errorText(err)); }
    finally { setBusy(false); }
  };

  const actionCardId = draft?.card?.card_id ?? purchaseCard?.card_id;
  const inlineActionCardId = visibleCards.some(card => card.card_id === actionCardId) ? actionCardId : undefined;
  const inlineHistoryCardId = visibleCards.some(card => card.card_id === historyCard?.card_id) ? historyCard?.card_id : undefined;
  const actionPanel = (<div ref={panel} tabIndex={-1} className="workbench-inline-panel">
    {chooseCard?.card_type==='card_select' && <label>选择要办理的银行卡<select value="" onChange={event=>{
      const selected=cards.find(card=>card.card_id===event.target.value);
      if(!selected)return;
      const intent=chooseCard.fields.intent;
      onSelectCard(selected.card_id);
      const tabs:bank.CardAction[]=[];
      if(intent.status_action)tabs.push(intent.status_action);
      if('single_txn_limit' in intent.prefill || 'daily_txn_limit' in intent.prefill)tabs.push('card_set_transaction_limits');
      if('credit_limit' in intent.prefill)tabs.push('card_adjust_credit_limit');
      if(CHANNELS.some(([key])=>key in intent.prefill))tabs.push('card_set_channels');
      open(initialCardAction(selected,tabs[0]??intent.tab??'card_set_transaction_limits'),selected);
      if(tabs.length>1)setDraft({action:'card_batch_update',card:selected,actions:tabs});
      fillCardSettings(intent.prefill);
    }}><option value="">请选择银行卡</option>{chooseCard.options.cards.map(card=><option key={card.option_id} value={card.option_id}>{card.label}</option>)}</select></label>}
    {draft && !operation && <div className="subscription-confirm">
      <p><strong>{ACTION_LABELS[draft.action]}{draft.card && ` · ${draft.card.card_number}`}</strong></p>
      {draft.actions && <p>{draft.actions.map(action=>ACTION_LABELS[action]).join('、')}</p>}
      {draft.action === 'card_apply_virtual' && <label>关联借记账户<select value={accountId} onChange={e => setAccountId(e.target.value)}>{eligibleAccounts.map(a => <option key={a.account_id} value={a.account_id}>{a.card_number}</option>)}</select></label>}
      {(draft.action === 'card_set_transaction_limits' || draft.actions?.includes('card_set_transaction_limits')) && draft.card && <>
        <label>单笔限额（元，银行上限 {yuan(draft.card.single_txn_cap_fen)}）<input type="number" min="0.01" step="0.01" value={singleLimit} onChange={e => setSingleLimit(e.target.value)} /></label>
        <label>单日限额（元，银行上限 {yuan(draft.card.daily_txn_cap_fen)}）<input type="number" min="0.01" step="0.01" value={dailyLimit} onChange={e => setDailyLimit(e.target.value)} /></label>
        <p className="hint">只调低限额需本人确认；调高任一项还需验证码。</p></>}
      {(draft.action === 'card_adjust_credit_limit' || draft.actions?.includes('card_adjust_credit_limit')) && draft.card && <>
        <label>新信用额度（元，银行核定上限 {yuan(draft.card.credit_limit_cap_fen)}，不低于已用 {yuan(draft.card.used_credit_fen)}）<input type="number" min="0.01" step="0.01" value={creditLimit} onChange={e => setCreditLimit(e.target.value)} /></label>
        <p className="hint">降额需本人确认；提额还需验证码。</p></>}
      {(draft.action === 'card_set_channels' || draft.actions?.includes('card_set_channels')) && <>
        {CHANNELS.map(([key, label]) => <label key={key}><input type="checkbox" checked={channels[key]} onChange={e => setChannels({ ...channels, [key]: e.target.checked })} /> {label}</label>)}
        <p className="hint">只关闭渠道需本人确认；打开任一渠道还需验证码。</p></>}
      {ACTION_HINTS[draft.action] && <p className="hint">{ACTION_HINTS[draft.action]}</p>}
      <div className="confirm"><button className="secondary" disabled={busy} onClick={close}>返回</button>
        <button disabled={busy || (draft.action === 'card_apply_virtual' && !accountId)} onClick={submitPreview}>{busy ? '正在校验…' : '生成确认信息'}</button></div>
    </div>}

    {operation && <div className="confirmation-summary">
      <CardOperationConfirmation operation={operation} title={ACTION_LABELS[operation.action]} cardNumber={draft?.card?.card_number} />
      <div className="confirm">
        {operation.allowed_actions.includes('cancel') && <button className="secondary" disabled={busy} onClick={() => run(() => bank.cancelCardOperation(operation))}>取消</button>}
        {operation.allowed_actions.includes('confirm') && <button disabled={busy} onClick={() => run(() => bank.confirmCardOperation(operation))}>{busy ? '处理中…' : operation.requires_mfa ? '确认，下一步验证' : '确认执行'}</button>}
        {operation.allowed_actions.includes('verify') && <WorkbenchVerification key={operation.operation_id}
          purpose="card" referenceId={operation.operation_id} factor={factor} onFactor={setFactor} code={code} onCode={setCode}
          disabled={busy} error={error} summary={<p>{ACTION_LABELS[operation.action]}</p>}
          onSubmit={() => factor ? run(() => bank.verifyCardOperation(operation, code, factor)) : undefined} />}
      </div>
    </div>}

    {purchaseCard && <div className="subscription-confirm">
      <p><strong>模拟消费 · {purchaseCard.card_number}</strong></p>
      <p className="hint">模拟商户发起的用卡交易：银行按卡片状态、有效期、渠道开关、单笔/单日限额及可用余额或信用额度实时决定批准或拒绝。</p>
      <label>商户<input maxLength={64} value={purchase.merchant} placeholder="例如：便利店" onChange={e => setPurchase({ ...purchase, merchant: e.target.value })} /></label>
      <label>金额（元）<input type="number" min="0.01" step="0.01" value={purchase.amount} onChange={e => setPurchase({ ...purchase, amount: e.target.value })} /></label>
      <label>渠道<select value={purchase.channel} onChange={e => setPurchase({ ...purchase, channel: e.target.value as bank.CardTransactionChannel })}>{PURCHASE_CHANNELS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <div className="confirm"><button className="secondary" disabled={busy} onClick={() => setPurchaseCard(null)}>关闭</button>
        <button disabled={busy || !purchase.amount || !purchase.merchant.trim()} onClick={submitPurchase}>{busy ? '银行授权中…' : '发起交易'}</button></div>
    </div>}
    </div>);
  const historyPanel = <div className="workbench-inline-panel">{historyCard && <div className="subscription-confirm card-transaction-history">
      <p><strong>交易记录 · {historyCard.card_number}</strong>（最近20笔，含被拒绝的交易）</p>
      {history.length === 0 ? <p className="hint">暂无用卡交易</p> : <ul className="history">{history.map(row => <li key={row.auth_id}>
        <span><strong>{row.merchant}</strong><small>{beijingTime(row.authorized_at)} · {PURCHASE_CHANNELS.find(([value]) => value === row.channel)?.[1] ?? row.channel}</small></span>
        <span className={row.approved ? 'out' : 'hint'}>{yuan(row.amount_fen)} · {row.approved ? '已批准' : row.message}</span>
      </li>)}</ul>}
    </div>}</div>;

  return <section className="card card-management">
    <div className="card-management-head">
      <button className="secondary" disabled={busy || eligibleAccounts.length === 0} onClick={() => open('card_apply_virtual')}>申请虚拟卡</button></div>
    {closedCount > 0 && <label className="hint"><input type="checkbox" checked={showClosed} onChange={e => setShowClosed(e.target.checked)} /> 显示已挂失/已注销卡片（{closedCount}）</label>}
    {status && <p className="notice" role="status">{status}</p>}
    {!inlineActionCardId && actionPanel}
    {!inlineHistoryCardId && historyPanel}
    {!cardsReady ? (!error && <p role="status">正在读取卡片…</p>) : visibleCards.length === 0 ? <p className="hint">暂无卡片</p> : <ul className="history card-list">{visibleCards.map(card => {
      const active = card.status === 'ACTIVE';
      return <li key={card.card_id} className={selectedCardId === card.card_id ? 'nova-selected-row' : undefined}>
        <span><strong>{cardKind(card)} · {card.card_number}</strong>
          <small>关联账户 {card.account_label}{card.valid_thru && ` · 有效期至 ${card.valid_thru}`}</small>
          {card.card_type === 'CREDIT' && <small>信用额度 {yuan(card.credit_limit_fen)} · 已用 {yuan(card.used_credit_fen)} · 可用 {yuan(card.available_credit_fen)}（银行核定上限 {yuan(card.credit_limit_cap_fen)}）</small>}
          <small>单笔限额 {yuan(card.single_txn_limit_fen)} · 单日限额 {yuan(card.daily_txn_limit_fen)}</small>
          {!closed(card) && <small>渠道：{CHANNELS.map(([key, label]) => `${label}${card[key] ? '开' : '关'}`).join(' · ')}</small>}
          {card.lock_reason && <small>锁定原因：{card.lock_reason}</small>}
          {card.lost_reported_at && <small>挂失时间（北京时间）：{beijingTime(card.lost_reported_at)}</small>}
          {card.replaced_by_card_id && <small>已补发新卡 {cards.find(c => c.card_id === card.replaced_by_card_id)?.card_number ?? '，卡片信息待刷新'}</small>}
          {card.cancelled_at && <small>注销时间（北京时间）：{beijingTime(card.cancelled_at)}</small>}</span>
        <div className="subscription-action"><strong data-card-status={card.status} className={active ? 'in' : closed(card) ? 'out' : 'hint'}>{STATUS_LABELS[card.status]}</strong>
          <div className="card-actions">
            {CARD_ACTION_OPTIONS.filter(({ action }) => availableCardActions(card).includes(action)).map(({ action, label, danger }) =>
              <button key={action} className={`secondary${danger ? ' card-danger' : ''}`} disabled={busy}
                onClick={() => open(action, card)}>{label}</button>)}
            {card.status !== 'CANCELLED' && card.status !== 'LOST' && <button className="secondary card-purchase" disabled={busy} onClick={() => openPurchase(card)}>模拟消费</button>}
            <button className="secondary card-history" disabled={busy} aria-pressed={historyCard?.card_id === card.card_id} onClick={() => toggleHistory(card)}>交易记录</button>
          </div></div>
        {inlineActionCardId === card.card_id && actionPanel}
        {inlineHistoryCardId === card.card_id && historyPanel}
      </li>;
    })}</ul>}



    {error && <div className="card-management-error">
      <p className="error" role="alert">{error}</p>
      {!cardsReady && <button type="button" className="secondary" onClick={() => { setError(''); void reload(); }}>重新读取卡片</button>}
    </div>}
  </section>;
}
