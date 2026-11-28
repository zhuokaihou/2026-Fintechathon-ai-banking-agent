import { trackCardSave } from './NovaTaskPresentation';
import {requestFeedback} from '../utils/requestFeedback';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import * as bank from '../services/bank';
import {
  cancelNovaTaskCard, changeNovaTaskCard, getNovaTaskSession, type NovaCardChanges, type NovaCardOperationCardView,
  type NovaCardSelectView, type NovaChatCardTask, type NovaVirtualCardView,
} from '../services/nova';
import CardOperationConfirmation from './CardManagement/CardOperationConfirmation';
import { SecondFactor } from './SecondFactor';
import { WorkbenchVerification } from './SecondFactor/VerificationDialog';
import { formatFen, yuanTextToFen } from '../utils/money';
import { ACTION_HINTS, ACTION_LABELS, CHANNELS, STATUS_LABELS } from './CardManagement/cardActions';
import { useTaskField } from './NovaTaskPresentation';

const yuan = (fen?: number | null) => fen == null ? '-' : formatFen(fen);
const errorText = requestFeedback;
const SETTING_TABS = new Set<bank.CardAction>(['card_set_transaction_limits', 'card_adjust_credit_limit', 'card_set_channels']);
const DANGER = new Set<bank.CardAction>(['card_report_lost', 'card_cancel_virtual']);
type Props = { task: NovaChatCardTask; sessionId: string; disabled: boolean; verificationInDialog?: boolean;
  onUpdated: (tasks: NovaChatCardTask[], nextCardId?: string) => void; onActivity?: () => void };

/** 卡片写入：本人在卡上的修改与 NOVA 的 manage_task_card 进入同一个服务端处理器。 */
function useCardWriter({ task, sessionId, disabled, onUpdated }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const view = task.card;
  const off = busy || disabled;
  const save = async (changes: NovaCardChanges) => {
    if (off) return;
    setBusy(true); setError('');
    try {
      const result = await trackCardSave(changeNovaTaskCard(sessionId, view.card_type, task.entry_id, view.version, changes));
      const card = result.card as { notice?: string | null } | null;
      onUpdated(result.card_operations ?? [], result.card_id);
      if (card?.notice) setError(card.notice);
    } catch (err) { setError(errorText(err)); }
    finally { setBusy(false); }
  };
  const dismiss = async () => {
    if (off) return;
    setBusy(true); setError('');
    try { onUpdated((await cancelNovaTaskCard(sessionId, view.card_type, task.entry_id, view.version)).card_operations ?? []); }
    catch (err) { setError(errorText(err)); }
    finally { setBusy(false); }
  };
  return { busy, setBusy, error, setError, off, save, dismiss };
}

/** 银行返回的确认信息与本人确认/验证码；只走卡片授权接口，NOVA 不能代为操作。 */
function OperationPanel({ task, sessionId, off, setBusy, setError, error, verificationInDialog, onUpdated, onActivity, onRevise, cancellable, onDismiss }: {
  task: NovaChatCardTask; sessionId: string; off: boolean; setBusy: (busy: boolean) => void; setError: (text: string) => void;
  error?: string; verificationInDialog?: boolean;
  onUpdated: (tasks: NovaChatCardTask[]) => void; onActivity?: () => void; onRevise?: () => void;
  cancellable: boolean; onDismiss: () => void;
}) {
  const [operation, setOperation] = useState<bank.CardOperation | null>(task.operation ?? null);
  const [code, setCode] = useState('');
  const [factor, setFactor] = useState<bank.SecondFactor | null>(null);
  useEffect(() => { setOperation(task.operation ?? null); }, [task.operation?.operation_id, task.operation?.status]);
  useEffect(() => { const clear = () => setCode(''); window.addEventListener('nova-clear-verification', clear); return () => window.removeEventListener('nova-clear-verification', clear); }, []);
  if (!operation) return null;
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
      const latest = await bank.getCardOperation(operation.operation_id).catch(() => null);
      if (latest) setOperation(latest);
    } finally { setBusy(false); }
  };
  const allowed = operation.allowed_actions ?? [];
  const open = allowed.length > 0;
  const actions = operation.batch_actions?.length ? operation.batch_actions : [operation.action];
  return <>
    <CardOperationConfirmation operation={operation} title={actions.map(action => ACTION_LABELS[action]).join('、')} cardNumber={operation.card?.card_number} />
    {open && actions.map(action => ACTION_HINTS[action] && <p key={action} className="hint">{ACTION_HINTS[action]}</p>)}
    {operation.status === 'COMPLETED' && operation.result && <p>当前状态：{STATUS_LABELS[operation.result.status]} · 单笔 {yuan(operation.result.single_txn_limit_fen)} · 单日 {yuan(operation.result.daily_txn_limit_fen)}</p>}
    {allowed.includes('verify') && !verificationInDialog && <div className="nova-transfer-verify">
      <SecondFactor purpose="card" referenceId={operation.operation_id} factor={factor} onChange={setFactor} onCode={setCode} disabled={off} />
      <input inputMode="numeric" maxLength={6} value={code} placeholder="6 位验证码" disabled={off}
        onChange={e => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
        onKeyDown={e => e.key === 'Enter' && code.length === 6 && factor && run(() => bank.verifyCardOperation(operation, code, factor))} />
    </div>}
    <div className="nova-transfer-actions">
      {allowed.includes('confirm') && onRevise && <button className="secondary" disabled={off} onClick={onRevise}>修改</button>}
      {cancellable && <button className="secondary" disabled={off} onClick={onDismiss}>取消任务</button>}
      {allowed.includes('confirm') && <button disabled={off} onClick={() => run(() => bank.confirmCardOperation(operation))}>{off ? '处理中…' : operation.requires_mfa ? '确认，下一步验证' : '确认执行'}</button>}
      {allowed.includes('verify') && (verificationInDialog
        ? <WorkbenchVerification key={operation.operation_id} purpose="card" referenceId={operation.operation_id}
            factor={factor} onFactor={setFactor} code={code} onCode={setCode} disabled={off} error={error}
            summary={<p>{actions.map(action => ACTION_LABELS[action]).join('、')}</p>}
            onSubmit={() => factor ? run(() => bank.verifyCardOperation(operation, code, factor)) : undefined} />
        : <button disabled={off || !factor || code.length !== 6} onClick={() => factor && run(() => bank.verifyCardOperation(operation, code, factor))}>{off ? '验证中…' : '提交验证'}</button>)}
    </div>
  </>;
}

function Shell({ title, subtitle, level, children, message }: { title: string; subtitle?: string; level?: string; children: ReactNode; message?: string }) {
  return <article className="card nova-transfer-card nova-card-operation" aria-label={title}>
    <div className="nova-transfer-card-head"><div><strong>{title}</strong>{subtitle && <small>{subtitle}</small>}</div>
      {level && <span className={`card-level card-level-${level}`}>{level === 'red' ? '🔴' : '🟡'}</span>}</div>
    {children}
    {message && <p className="error" role="alert">{message}</p>}
  </article>;
}

const subtitleOf = (editing: boolean, operation?: bank.CardOperation | null) => editing ? '填写后生成确认信息 · 尚未执行'
  : operation?.allowed_actions.length ? `${operation.permission_level === 'red' ? '需确认 + 验证码' : '需本人确认'} · 尚未执行` : operation?.message;

/** 申请虚拟卡：选关联借记账户，生成确认信息后本人确认。 */
function VirtualCard(props: Props) {
  const { task } = props;
  const view = task.card as NovaVirtualCardView;
  const writer = useCardWriter(props);
  const editing = view.status === 'DRAFT';
  const operation = task.operation ?? null;
  return <Shell title="申请虚拟卡" subtitle={subtitleOf(editing, operation)} level={!editing ? operation?.permission_level : undefined}
    message={writer.error || view.notice || undefined}>
    {editing ? <form className="nova-collection-form" onSubmit={event => { event.preventDefault(); void writer.save({ submit: true }); }}>
      <label>关联借记账户<select value={view.fields.account_id ?? ''} disabled={writer.off}
        onChange={e => void writer.save({ set: { account_id: e.target.value } })}>
        <option value="">请选择账户</option>
        {view.options.accounts.map(a => <option key={a.option_id} value={a.option_id}>{a.label}</option>)}</select></label>
      <p className="hint">请在下一步核对开卡信息。</p>
      <div className="nova-transfer-actions">
        <button type="button" className="secondary" disabled={writer.off} onClick={() => void writer.dismiss()}>取消任务</button>
        <button type="submit" disabled={writer.off || view.missing_fields.length > 0}>{writer.busy ? '正在校验…' : '生成确认信息'}</button>
      </div>
    </form> : <OperationPanel {...props} off={writer.off} setBusy={writer.setBusy} setError={writer.setError} error={writer.error}
      cancellable={view.cancellable} onDismiss={() => void writer.dismiss()} />}
  </Shell>;
}

/** 选卡卡：只让本人选择要办理的银行卡；选定后服务端打开这张卡的综合卡并带上原本要办的事。 */
function SelectCard(props: Props) {
  const view = props.task.card as NovaCardSelectView;
  const writer = useCardWriter(props);
  return <Shell title="选择银行卡" subtitle="选定后打开这张卡的综合任务卡 · 尚未执行" message={writer.error || undefined}>
    {view.fields.intent_summary && <p className="hint">要办理：{view.fields.intent_summary}</p>}
    <label>要办理的银行卡<select value="" disabled={writer.off || !view.editable}
      onChange={e => { if (e.target.value) void writer.save({ set: { card_id: e.target.value } }); }}>
      <option value="">{view.options.cards.length ? '请选择银行卡' : '没有可以办理的银行卡'}</option>
      {view.options.cards.map(c => <option key={c.option_id} value={c.option_id}>{c.label}</option>)}</select></label>
    <div className="nova-transfer-actions">
      <button type="button" className="secondary" disabled={writer.off} onClick={() => void writer.dismiss()}>取消任务</button>
    </div>
  </Shell>;
}

type Limits = { single_txn_limit: string; daily_txn_limit: string; credit_limit: string };

function sameLimit(left: string, right: string): boolean {
  const amount = yuanTextToFen(left);
  return left === right || (amount !== null && amount === yuanTextToFen(right));
}

/** 综合卡：绑定一张银行卡，横条切换栏目，可同时记录多项修改，一次生成确认信息、一次确认。 */
function OperationCard(props: Props) {
  const { task } = props;
  const view = task.card as NovaCardOperationCardView;
  const fields = view.fields;
  const bankCard = task.bank_card ?? null;
  const writer = useCardWriter(props);
  const limitsOf = (): Limits => ({ single_txn_limit: fields.single_txn_limit ?? '', daily_txn_limit: fields.daily_txn_limit ?? '',
    credit_limit: fields.credit_limit ?? '' });
  const [singleLimit,setSingleLimit]=useTaskField('singleLimit',()=>limitsOf().single_txn_limit);
  const [dailyLimit,setDailyLimit]=useTaskField('dailyLimit',()=>limitsOf().daily_txn_limit);
  const [creditLimit,setCreditLimit]=useTaskField('creditLimit',()=>limitsOf().credit_limit);
  const limits:Limits={single_txn_limit:singleLimit,daily_txn_limit:dailyLimit,credit_limit:creditLimit};
  const setLimits=(value:Limits)=>{
    setSingleLimit(value.single_txn_limit);setDailyLimit(value.daily_txn_limit);setCreditLimit(value.credit_limit);
  };
  const savedLimits = useRef(limitsOf());
  const [revising, setRevising] = useState(false);
  useEffect(() => {
    const before = savedLimits.current;
    const saved = limitsOf();
    const refresh = (local: string, key: keyof Limits) =>
      view.status !== 'DRAFT' || sameLimit(local, before[key]) || sameLimit(local, saved[key]) ? saved[key] : local;
    savedLimits.current = saved;
    setSingleLimit(local => refresh(local, 'single_txn_limit'));
    setDailyLimit(local => refresh(local, 'daily_txn_limit'));
    setCreditLimit(local => refresh(local, 'credit_limit'));
    setRevising(false);
  }, [view.version, task.operation?.operation_id, task.operation?.status]);
  const editing = view.status === 'DRAFT' || (revising && view.editable);
  const tab = fields.tab;
  const operation = task.operation ?? null;
  const dirtyLimits = () => Object.fromEntries((['single_txn_limit', 'daily_txn_limit', 'credit_limit'] as const)
    .filter(key => key in fields && limits[key] !== '' && !sameLimit(limits[key], fields[key] ?? '')).map(key => [key, limits[key]]));
  const saveLimits = () => { const set = dirtyLimits(); if (Object.keys(set).length) void writer.save({ set }); };
  const tabs = view.options.tabs.filter(item => item.available);
  const statusOption = tab && !SETTING_TABS.has(tab) ? view.options.status_actions.find(item => item.option_id === tab) : undefined;
  const title = fields.card_label ? `银行卡 · ${fields.card_label}` : '银行卡综合操作';
  return <Shell title={title} subtitle={subtitleOf(editing, operation)} level={!editing ? operation?.permission_level : undefined}
    message={writer.error || view.notice || undefined}>
    {bankCard && <div className="nova-card-current" aria-label="当前卡片设置">
      <span>{bankCard.card_type === 'CREDIT' ? '信用卡' : bankCard.is_virtual ? '虚拟借记卡' : '借记卡'} 尾号 {bankCard.card_number.replace(/\D/g, '').slice(-4)} · {STATUS_LABELS[bankCard.status]}</span>
      <span>单笔 {yuan(bankCard.single_txn_limit_fen)} · 单日 {yuan(bankCard.daily_txn_limit_fen)}</span>
      {bankCard.card_type === 'CREDIT' && <span>信用额度 {yuan(bankCard.credit_limit_fen)}</span>}
    </div>}
    {editing && tabs.length > 0 && <nav className="nova-card-actions" aria-label="这张卡可办理的栏目">
      {tabs.map(item => <button key={item.option_id} type="button" className={`secondary${DANGER.has(item.option_id) ? ' card-danger' : ''}`}
        aria-pressed={item.selected} disabled={writer.off}
        onClick={() => { if (!item.selected) void writer.save({ set: { tab: item.option_id } }); }}>
        {item.label}{item.pending && <span className="nova-card-pending" aria-label="有待办修改"> ●</span>}</button>)}
    </nav>}
    {editing && <form className="nova-collection-form" onSubmit={event => { event.preventDefault(); void writer.save({ set: dirtyLimits(), submit: true }); }}>
      {tab === 'card_set_transaction_limits' && <>
        <label>单笔限额（元{bankCard ? `，银行上限 ${yuan(bankCard.single_txn_cap_fen)}` : ''}）<input type="number" min="0.01" step="0.01" value={limits.single_txn_limit} disabled={writer.off}
          onChange={e => setLimits({ ...limits, single_txn_limit: e.target.value })} onBlur={saveLimits} /></label>
        <label>单日限额（元{bankCard ? `，银行上限 ${yuan(bankCard.daily_txn_cap_fen)}` : ''}）<input type="number" min="0.01" step="0.01" value={limits.daily_txn_limit} disabled={writer.off}
          onChange={e => setLimits({ ...limits, daily_txn_limit: e.target.value })} onBlur={saveLimits} /></label>
        <p className="hint">只调低限额需本人确认；调高任一项还需验证码。</p></>}
      {tab === 'card_adjust_credit_limit' && <>
        <label>新信用额度（元{bankCard ? `，核定上限 ${yuan(bankCard.credit_limit_cap_fen)}，不低于已用 ${yuan(bankCard.used_credit_fen)}` : ''}）
          <input type="number" min="0.01" step="0.01" value={limits.credit_limit} disabled={writer.off}
            onChange={e => setLimits({ ...limits, credit_limit: e.target.value })} onBlur={saveLimits} /></label>
        <p className="hint">降额需本人确认；提额还需验证码。</p></>}
      {tab === 'card_set_channels' && <fieldset disabled={writer.off}><legend>交易渠道</legend>
        {CHANNELS.map(([key, label]) => <label key={key} className="check-option"><input type="checkbox" checked={!!fields[key]}
          onChange={e => void writer.save({ set: { [key]: e.target.checked } })} /> {label}</label>)}
        <p className="hint">只关闭渠道需本人确认；打开任一渠道还需验证码。</p></fieldset>}
      {statusOption && <>
        <label className="check-option"><input type="checkbox" checked={fields.status_action === statusOption.option_id} disabled={writer.off}
          onChange={e => void writer.save(e.target.checked ? { set: { status_action: statusOption.option_id } } : { clear: ['status_action'] })} />
          本次办理：{statusOption.label}</label>
        {ACTION_HINTS[statusOption.option_id] && <p className="hint">{ACTION_HINTS[statusOption.option_id]}</p>}</>}
      {view.pending_changes.length > 0 ? <div aria-label="待办修改"><p className="hint">将一并办理：</p>
        <ul className="history">{view.pending_changes.map(item => <li key={item}><span>{item}</span></li>)}</ul></div>
        : <p className="hint">卡上还没有要办理的修改：在上方栏目里填写新的限额、额度、渠道，或勾选要办理的操作。</p>}
      {view.blocking && <p className="error" role="alert">{view.blocking}</p>}
      <p className="hint">多项修改合并核对，按最高验证要求确认。</p>
      <div className="nova-transfer-actions">
        {operation && operation.allowed_actions.length > 0 && <button type="button" className="secondary" disabled={writer.off} onClick={() => setRevising(false)}>返回确认信息</button>}
        <button type="button" className="secondary" disabled={writer.off} onClick={() => void writer.dismiss()}>取消任务</button>
        <button type="submit" disabled={writer.off || (view.pending_changes.length === 0 && !Object.keys(dirtyLimits()).length) || !!view.blocking}>{writer.busy ? '正在校验…' : '生成确认信息'}</button>
      </div>
    </form>}
    {!editing && <OperationPanel {...props} off={writer.off} setBusy={writer.setBusy} setError={writer.setError} error={writer.error}
      cancellable={view.cancellable} onDismiss={() => void writer.dismiss()} onRevise={() => setRevising(true)} />}
  </Shell>;
}

/** NOVA 识别出的银行卡操作在聊天中以任务卡办理：申请虚拟卡、选卡、综合卡三种。 */
export default function NovaCardOperationCard(props: Props) {
  const type = props.task.card.card_type;
  if (type === 'card_virtual') return <VirtualCard {...props} />;
  if (type === 'card_select') return <SelectCard {...props} />;
  return <OperationCard {...props} />;
}
