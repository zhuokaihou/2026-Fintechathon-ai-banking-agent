import {requestFeedback} from '../utils/requestFeedback';
import { useEffect, useState } from 'react';
import * as bank from '../services/bank';
import { cancelNovaTaskCard, changeNovaTaskCard, getNovaTaskSession, type NovaChatCardTask, type NovaCardChanges } from '../services/nova';
import { beijingTime } from '../utils/time';
import { SecondFactor } from './SecondFactor';
import { formatFen } from '../utils/money';
import { ACTION_HINTS, ACTION_LABELS, CARD_ACTION_OPTIONS, CHANNELS, STATUS_LABELS } from './CardManagement/cardActions';

const EDITABLE = new Set<bank.CardAction>(['card_apply_virtual', 'card_set_transaction_limits', 'card_adjust_credit_limit', 'card_set_channels']);
const yuan = (fen?: number | null) => fen == null ? '-' : formatFen(fen);
const changeValue = (change: bank.CardChange, value?: boolean | number | string | null) => {
  if (value == null) return '无';
  if (typeof value === 'boolean') return value ? '开启' : '关闭';
  if (change.unit === 'fen' && typeof value === 'number') return yuan(value);
  return STATUS_LABELS[String(value)] ?? String(value);
};
const errorText=requestFeedback;
type Limits = { single_txn_limit: string; daily_txn_limit: string; credit_limit: string };

/** NOVA 识别出的卡片操作在聊天中以任务卡办理。卡上字段与 NOVA 写入的是同一张卡：本人修改、生成确认信息都走统一任务卡接口；
 * 确认与验证码只由本人在卡上完成，走卡片授权接口。 */
export default function NovaCardOperationCard({ task, sessionId, disabled, onUpdated, onActivity }: {
  task: NovaChatCardTask; sessionId: string; disabled: boolean;
  onUpdated: (tasks: NovaChatCardTask[]) => void; onActivity?: () => void;
}) {
  const view = task.card;
  const fields = view.fields;
  const bankCard = task.bank_card ?? null;
  const limitsOf = (): Limits => ({ single_txn_limit: fields.single_txn_limit ?? '', daily_txn_limit: fields.daily_txn_limit ?? '',
    credit_limit: fields.credit_limit ?? '' });
  const [limits, setLimits] = useState<Limits>(limitsOf);
  const [operation, setOperation] = useState<bank.CardOperation | null>(task.operation ?? null);
  const [revising, setRevising] = useState(false);
  const [code, setCode] = useState('');
  useEffect(()=>{const clear=()=>setCode('');window.addEventListener('nova-clear-verification',clear);return()=>window.removeEventListener('nova-clear-verification',clear);},[]);
  const [factor, setFactor] = useState<bank.SecondFactor | null>({ method: 'totp' });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  // 卡片版本变化（本人或 NOVA 修改）时以服务端卡片为准。
  useEffect(() => { setLimits(limitsOf()); setOperation(task.operation ?? null); setRevising(false); },
    [view.version, task.operation?.operation_id, task.operation?.status]);

  const action = fields.action;
  const editing = view.status === 'DRAFT' || (revising && view.editable);
  const off = busy || disabled;
  const save = async (changes: NovaCardChanges) => {
    if (off) return;
    setBusy(true); setError('');
    try {
      const result = await changeNovaTaskCard(sessionId, 'card_operation', task.entry_id, view.version, changes);
      onUpdated(result.card_operations ?? []);
      const card = (result.card as { notice?: string | null } | null);
      if (card?.notice) setError(card.notice);
    } catch (err) { setError(errorText(err)); }
    finally { setBusy(false); }
  };
  const dirtyLimits = () => Object.fromEntries((['single_txn_limit', 'daily_txn_limit', 'credit_limit'] as const)
    .filter(key => key in fields && limits[key] !== (fields[key] ?? '') && limits[key] !== '').map(key => [key, limits[key]]));
  const saveLimits = () => { const set = dirtyLimits(); if (Object.keys(set).length) void save({ set }); };
  const submitForm = () => void save({ set: dirtyLimits(), submit: true });
  const dismiss = async () => {
    if (off) return;
    setBusy(true); setError('');
    try { onUpdated((await cancelNovaTaskCard(sessionId, 'card_operation', task.entry_id, view.version)).card_operations ?? []); }
    catch (err) { setError(errorText(err)); }
    finally { setBusy(false); }
  };

  const run = async (step: () => Promise<bank.CardOperation>) => {
    if (off) return;
    setBusy(true); setError('');
    try {
      const result = await step();
      setOperation(result); setCode('');
      if (result.status === 'COMPLETED') {
        onActivity?.();
        try { onUpdated((await getNovaTaskSession(sessionId)).card_operations ?? []); }
        catch { setError('操作已完成，但卡片状态刷新失败；请重新打开对话核对。'); }
      }
    } catch (err) {
      setError(errorText(err)); setCode('');
      // 授权可能已推进（过期、验证锁定、银行拒绝），以服务端为准。
      if (operation) { const latest = await bank.getCardOperation(operation.operation_id).catch(() => null); if (latest) setOperation(latest); }
    } finally { setBusy(false); }
  };

  const available = new Set(view.options.actions.filter(item => item.available).map(item => item.option_id));
  const allowed = operation?.allowed_actions ?? [];
  const open = allowed.length > 0;
  const subtitle = editing ? '填写后生成确认信息 · 尚未执行'
    : open ? `${operation!.permission_level === 'red' ? '需确认 + 验证码' : '需本人确认'} · 尚未执行` : operation?.message;
  const notice = view.notice;

  return <article className="card nova-transfer-card nova-card-operation" aria-label="卡片操作任务">
    <div className="nova-transfer-card-head"><div>
      <strong>{fields.card_label ? `卡片操作 · ${fields.card_label}` : ACTION_LABELS[action]}</strong>
      <small>{subtitle}</small>
    </div>{operation && !editing && <span className={`card-level card-level-${operation.permission_level}`}>{operation.permission_level === 'red' ? '🔴' : '🟡'}</span>}</div>

    {bankCard && <div className="nova-card-current" aria-label="当前卡片设置">
      <span>{bankCard.card_type === 'CREDIT' ? '信用卡' : bankCard.is_virtual ? '虚拟借记卡' : '借记卡'} · {STATUS_LABELS[bankCard.status]}</span>
      <span>单笔 {yuan(bankCard.single_txn_limit_fen)} · 单日 {yuan(bankCard.daily_txn_limit_fen)}</span>
      {bankCard.card_type === 'CREDIT' && <span>信用额度 {yuan(bankCard.credit_limit_fen)}</span>}
    </div>}
    {bankCard && available.size > 0 && <nav className="nova-card-actions" aria-label="这张卡可办理的操作">
      {CARD_ACTION_OPTIONS.filter(item => available.has(item.action)).map(({ action: option, label, danger }) =>
        <button key={option} type="button" className={`secondary${danger ? ' card-danger' : ''}`}
          aria-pressed={action === option} disabled={off || !view.editable}
          onClick={() => { if (option !== action) { setRevising(true); void save({ set: { action: option } }); } }}>{label}</button>)}
    </nav>}
    {bankCard && editing && !available.has(action) && <div className="nova-card-unavailable">
      <p>{available.size ? '当前栏目已不可办理，请选择上方可用操作。' : '这张卡当前没有可办理的操作。'}</p>
      <button type="button" className="secondary" disabled={off} onClick={() => void dismiss()}>关闭任务卡</button>
    </div>}
    {editing && (!bankCard || available.has(action)) && <form className="nova-collection-form" onSubmit={event => { event.preventDefault(); submitForm(); }}>
      <p className="hint">{ACTION_LABELS[action]} · 核对后生成确认信息</p>
      {action === 'card_apply_virtual' ? <label>关联借记账户<select value={fields.account_id ?? ''} disabled={off}
          onChange={e => void save({ set: { account_id: e.target.value } })}>
        <option value="">请选择账户</option>
        {view.options.accounts.map(a => <option key={a.option_id} value={a.option_id}>{a.label}</option>)}</select></label>
      : <label>选择卡片<select value={fields.card_id ?? ''} disabled={off} onChange={e => void save({ set: { card_id: e.target.value } })}>
        <option value="">{view.options.cards.length ? '请选择卡片' : '没有可办理此操作的卡片'}</option>
        {view.options.cards.map(c => <option key={c.option_id} value={c.option_id}>{c.label}</option>)}</select></label>}
      {action === 'card_set_transaction_limits' && <>
        <label>单笔限额（元{bankCard ? `，银行上限 ${yuan(bankCard.single_txn_cap_fen)}` : ''}）<input type="number" min="0.01" step="0.01" value={limits.single_txn_limit} disabled={off}
          onChange={e => setLimits({ ...limits, single_txn_limit: e.target.value })} onBlur={saveLimits} /></label>
        <label>单日限额（元{bankCard ? `，银行上限 ${yuan(bankCard.daily_txn_cap_fen)}` : ''}）<input type="number" min="0.01" step="0.01" value={limits.daily_txn_limit} disabled={off}
          onChange={e => setLimits({ ...limits, daily_txn_limit: e.target.value })} onBlur={saveLimits} /></label>
        <p className="hint">只调低限额需本人确认；调高任一项还需验证码。</p></>}
      {action === 'card_adjust_credit_limit' && <>
        <label>新信用额度（元{bankCard ? `，核定上限 ${yuan(bankCard.credit_limit_cap_fen)}，不低于已用 ${yuan(bankCard.used_credit_fen)}；当前 ${yuan(bankCard.credit_limit_fen)}` : ''}）
          <input type="number" min="0.01" step="0.01" value={limits.credit_limit} disabled={off} placeholder="请输入新额度"
            onChange={e => setLimits({ ...limits, credit_limit: e.target.value })} onBlur={saveLimits} /></label>
        <p className="hint">降额需本人确认；提额还需验证码。</p></>}
      {action === 'card_set_channels' && <fieldset disabled={off}><legend>交易渠道</legend>
        {CHANNELS.map(([key, label]) => <label key={key} className="check-option"><input type="checkbox" checked={!!fields[key]}
          onChange={e => void save({ set: { [key]: e.target.checked } })} /> {label}</label>)}
        <p className="hint">只关闭渠道需本人确认；打开任一渠道还需验证码。</p></fieldset>}
      {ACTION_HINTS[action] && <p className="hint">{ACTION_HINTS[action]}</p>}
      {view.missing_fields.length > 0 && <p className="hint">还需填写：{view.missing_fields.join('、')}</p>}
      <p className="hint">提交后由银行校验并返回变更明细，尚不会执行。</p>
      <div className="nova-transfer-actions">
        {operation && open && <button type="button" className="secondary" disabled={off} onClick={() => setRevising(false)}>返回确认信息</button>}
        <button type="button" className="secondary" disabled={off} onClick={() => void dismiss()}>取消任务</button>
        <button type="submit" disabled={off || view.missing_fields.length > 0}>{busy ? '正在校验…' : '生成确认信息'}</button>
      </div>
    </form>}

    {!editing && operation && <>
      {open && <p>{operation.message}</p>}
      {operation.changes.length > 0 && <ul className="history">{operation.changes.map(change => <li key={change.field}>
        <span>{change.label}</span><span>{changeValue(change, change.before)} → <strong>{changeValue(change, change.after)}</strong></span>
      </li>)}</ul>}
      {open && ACTION_HINTS[operation.action] && <p className="hint">{ACTION_HINTS[operation.action]}</p>}
      {open && <small className="hint">以上数值均由银行返回；确认有效期至（北京时间）{beijingTime(operation.expires_at)}。NOVA 不能代为确认或输入验证码。</small>}
      {operation.status === 'COMPLETED' && operation.result && <p>当前状态：{STATUS_LABELS[operation.result.status]} · 单笔 {yuan(operation.result.single_txn_limit_fen)} · 单日 {yuan(operation.result.daily_txn_limit_fen)}</p>}
      {allowed.includes('verify') && <div className="nova-transfer-verify">
        <SecondFactor purpose="card" referenceId={operation.operation_id} factor={factor} onChange={setFactor} disabled={off} />
        <input inputMode="numeric" maxLength={6} value={code} placeholder="6 位验证码" disabled={off}
          onChange={e => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
          onKeyDown={e => e.key === 'Enter' && code.length === 6 && factor && run(() => bank.verifyCardOperation(operation, code, factor))} />
      </div>}
      <div className="nova-transfer-actions">
        {allowed.includes('confirm') && EDITABLE.has(operation.action) && <button className="secondary" disabled={off} onClick={() => setRevising(true)}>修改</button>}
        {view.cancellable && <button className="secondary" disabled={off} onClick={() => void dismiss()}>取消任务</button>}
        {allowed.includes('confirm') && <button disabled={off} onClick={() => run(() => bank.confirmCardOperation(operation))}>{busy ? '处理中…' : operation.requires_mfa ? '确认，下一步验证' : '确认执行'}</button>}
        {allowed.includes('verify') && <button disabled={off || !factor || code.length !== 6} onClick={() => factor && run(() => bank.verifyCardOperation(operation, code, factor))}>{busy ? '验证中…' : '提交验证'}</button>}
      </div>
    </>}
    {(error || notice) && <p className="error" role="alert">{error || notice}</p>}
  </article>;
}
