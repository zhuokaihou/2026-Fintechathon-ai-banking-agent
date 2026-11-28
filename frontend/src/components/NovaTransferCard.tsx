import {requestFeedback} from '../utils/requestFeedback';
import { captureActiveSession } from '../utils/sessionAuthentication';
import {trackCardSave, useTaskField} from './NovaTaskPresentation';
import {useCardAutosave} from './useCardAutosave';
import { FormEvent, useEffect, useId, useRef, useState } from 'react';
import * as bank from '../services/bank';
import { changeNovaTaskCard, getNovaTaskSession, NovaTaskSession, NovaTransferCardChanges, NovaTransferTask } from '../services/nova';
import { SecondFactor } from './SecondFactor';
import { formatFen, yuanTextToFen } from '../utils/money';
import { beijingInput, fromBeijingInput } from '../utils/time';
import { transferReviewStatus } from './TransferConfirmation';
import TransferTiming from './TransferTiming';
import NovaTransferReview from './NovaTransferReview';
import './novaTransferCard.css';

type Props = {
  manual?:boolean;
  task: NovaTransferTask; session: NovaTaskSession;
  disabled: boolean; onUpdated: (session: NovaTaskSession) => void;
  onTransferActivity?: () => void;
};

const errorText=requestFeedback;

const digits = (value: string) => value.replace(/\D/g, '');
/** 号码要输完整才写回卡片，输到一半离开输入框时先不保存。 */
const phoneComplete = (value: string) => digits(value).length >= 11;
const cardComplete = (value: string) => digits(value).length >= 16;
const contactRequirements = new Set(['完整手机号或完整银行卡号', '同名收款人的完整手机号或银行卡号', '收款账号']);
const inlineRequirements = new Set(['收款人姓名', '转账金额', '付款账户', '定时执行时间', ...contactRequirements]);
const missingMark = <span className="nova-missing-mark" aria-hidden="true">*</span>;

/** 卡片字段只来自统一任务卡视图 task.card；本人修改与 NOVA 修改写入的是同一张卡。 */
function formValues(task: NovaTransferTask) {
  const fields = task.card.fields;
  return {
    recipient: fields.recipient ?? '', amount: fields.amount_fen == null ? '' : (fields.amount_fen / 100).toFixed(2),
    phone: fields.recipient_phone_masked ?? '', card: fields.recipient_card_masked ?? '',
    payer: fields.payer_account_id ?? '', note: fields.note ?? '',
    executionMode: fields.execution_mode ?? 'instant',
    scheduledAt: fields.scheduled_at ? beijingInput(new Date(fields.scheduled_at)) : '',
  };
}

function planKey(task?: bank.TaskSnapshot | null) {
  return task?.confirmation_card ? JSON.stringify([task.task_id, task.plan_version, task.confirmation_card.card_id]) : null;
}

export default function NovaTransferCard({ task, session, disabled,
  onUpdated, onTransferActivity }: Props) {
  const view = task.card;
  const initial = formValues(task);
  const recipientId = useId();
  const [recipient, setRecipient] = useTaskField('recipient',initial.recipient);
  const [amount, setAmount] = useTaskField('amount',initial.amount);
  const [phone, setPhone] = useTaskField('phone',initial.phone);
  const [card, setCard] = useTaskField('card',initial.card);
  const [clearPhone, setClearPhone] = useTaskField('clearPhone',false);
  const [clearCard, setClearCard] = useTaskField('clearCard',false);
  const [payer, setPayer] = useTaskField('payer',initial.payer);
  const [note, setNote] = useTaskField('note',initial.note);
  const [executionMode, setExecutionMode] = useTaskField<'instant' | 'scheduled'>('executionMode',initial.executionMode);
  const [scheduledAt, setScheduledAt] = useTaskField('scheduledAt',initial.scheduledAt);
  const [snapshot, setSnapshot] = useState<bank.TaskSnapshot | null>(null);
  const [factor, setFactor] = useState<bank.SecondFactor | null>(null);
  const [code, setCode] = useState('');
  useEffect(()=>{const clear=()=>setCode('');window.addEventListener('nova-clear-verification',clear);return()=>window.removeEventListener('nova-clear-verification',clear);},[]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const visible = snapshot || task.task || null;
  const succeeded = task.status === 'SUCCEEDED' || visible?.outcome === 'SUCCEEDED';
  const scheduled = visible?.phase === 'WAITING_EXECUTION' && !!visible.scheduled_at;
  useEffect(() => { setSnapshot(null); }, [task.task?.task_id, task.task?.state_version, task.task?.plan_version, task.task?.outcome]);
  const ended = task.status === 'CANCELLED' || visible?.phase === 'FINISHED';
  const verifying = Boolean(visible?.allowed_actions.includes('verify'));
  const [editingVerification, setEditingVerification] = useState(false);
  const [reviewedPlan, setReviewedPlan] = useState<string | null>(null);
  const verificationPanel = useRef<HTMLFormElement>(null);
  const newPhone = phone !== initial.phone && !!phone;
  const newCard = card !== initial.card && !!card;
  const missingRecipient = !recipient.trim();
  const missingAmount = !amount.trim();
  const missingPayer = view.missing_fields.includes('付款账户') &&
    !view.options.payer_accounts.some(account => account.option_id === payer);
  const needsContact = view.missing_fields.some(field => contactRequirements.has(field)) ||
    clearPhone || clearCard || view.options.candidates.some(option => option.kind === 'similar_recipient');
  const missingContact = needsContact && !phone && !card;
  const missingPhone = missingContact || (newPhone && !phoneComplete(phone));
  const missingCard = missingContact || (newCard && !cardComplete(card));
  const dirty = recipient !== initial.recipient || amount !== initial.amount ||
    phone !== initial.phone || card !== initial.card ||
    clearPhone || clearCard || payer !== initial.payer || note !== initial.note ||
    executionMode !== initial.executionMode ||
    (executionMode === 'scheduled' && scheduledAt !== initial.scheduledAt);
  const canSave = !ended && view.editable && (!visible || visible.allowed_actions.includes('modify'));
  const needsReview = !visible?.confirmation_card || reviewedPlan !== planKey(visible) || dirty;
  const showForm = !ended && !scheduled && (verifying ? editingVerification && canSave :
    !visible?.confirmation_card || (canSave && needsReview && !visible.allowed_actions.includes('accept') && !visible.allowed_actions.includes('reconcile')));
  const readOnly = disabled || busy || !canSave;
  useEffect(() => {
    if (!verifying) setEditingVerification(false);
    else if (!editingVerification) verificationPanel.current?.scrollIntoView({ block: 'nearest' });
  }, [verifying, editingVerification]);
  type Values = ReturnType<typeof formValues> & { clearPhone: boolean; clearCard: boolean };
  /** 字段改完即写回卡片：文本与金额在离开输入框时保存，下拉框、清除号码、执行方式与时间在变化时保存。 */
  const editor = useCardAutosave<Values, NovaTransferCardChanges>({
    resetKey: view.card_id, version: view.version, enabled: !disabled && canSave,
    initial: { ...initial, clearPhone: false, clearCard: false },
    values: { recipient, amount, phone, card, payer, note, executionMode, scheduledAt, clearPhone, clearCard },
    setters: { recipient: setRecipient, amount: setAmount, phone: setPhone, card: setCard, payer: setPayer,
      note: setNote, executionMode: value => setExecutionMode(value as 'instant' | 'scheduled'),
      scheduledAt: setScheduledAt, clearPhone: setClearPhone, clearCard: setClearCard },
    build: (next, saved) => {
      const changes = changedFields(next, saved);
      return typeof changes === 'string' || changes.set || changes.clear ? changes : null;
    },
    unsaved: (next, saved) => [
      ...(next.phone !== saved.phone && next.phone && !phoneComplete(next.phone) ? ['phone' as const] : []),
      ...(next.card !== saved.card && next.card && !cardComplete(next.card) ? ['card' as const] : []),
      ...(next.executionMode === 'scheduled' && next.scheduledAt !== saved.scheduledAt && !scheduleValid(next.scheduledAt)
        ? ['scheduledAt' as const] : []),
    ],
    save: async (changes, version) => {
      const updated = await changeNovaTaskCard(session.session_id, 'transfer', task.chat_task_id, version, changes);
      onUpdated(updated);
      return updated.card?.version;
    },
  });
  const { autosave, persist, saving } = editor;

  async function refresh() {
    const updated = await getNovaTaskSession(session.session_id);
    onUpdated(updated);
    return updated;
  }

  const scheduleValid = (value: string) => !!value && new Date(fromBeijingInput(value)).getTime() > Date.now();

  /** 只提交本人改动的字段；未改动的字段保持卡片现状（包括 NOVA 刚写入的内容）。
   *  号码未输完整、定时时间未选好时这一项先不提交，其余改动照常写回。 */
  function changedFields(next: Values, saved: Values): NovaTransferCardChanges | string {
    const set: NonNullable<NovaTransferCardChanges['set']> = {};
    const clear: NonNullable<NovaTransferCardChanges['clear']> = [];
    if (next.recipient.trim() !== saved.recipient) {
      if (next.recipient.trim()) set.recipient = next.recipient.trim(); else clear.push('recipient');
    }
    if (next.amount.trim() !== saved.amount) {
      if (!next.amount.trim()) clear.push('amount');
      else {
        const fen = yuanTextToFen(next.amount);
        if (fen === null) return '请填写有效的转账金额（最多两位小数）';
        set.amount_fen = fen;
      }
    }
    if (next.phone !== saved.phone && next.phone) { if (phoneComplete(next.phone)) set.recipient_phone = next.phone.trim(); }
    else if (next.clearPhone && saved.phone) clear.push('recipient_phone');
    if (next.card !== saved.card && next.card) { if (cardComplete(next.card)) set.recipient_card = next.card.trim(); }
    else if (next.clearCard && saved.card) clear.push('recipient_card');
    if (next.payer !== saved.payer) { if (next.payer) set.payer_account_id = next.payer; else clear.push('payer_account_id'); }
    if (next.note.trim() !== saved.note) { if (next.note.trim()) set.note = next.note.trim(); else clear.push('note'); }
    if (next.executionMode !== saved.executionMode) set.execution_mode = next.executionMode;
    if (next.executionMode === 'scheduled' && next.scheduledAt !== saved.scheduledAt && scheduleValid(next.scheduledAt)) {
      set.scheduled_at = fromBeijingInput(next.scheduledAt);
    }
    return { ...(Object.keys(set).length ? { set } : {}), ...(clear.length ? { clear } : {}) };
  }

  async function submit(changes: NovaTransferCardChanges, done: string) {
    setBusy(true); setError(''); setNotice('');
    try {
      const updated = await trackCardSave(changeNovaTaskCard(session.session_id, 'transfer', task.chat_task_id, view.version, changes));
      onUpdated(updated);
      setNotice(done);
    } catch (failure) { setError(errorText(failure)); await refresh().catch(() => {}); }
    finally { setBusy(false); }
  }

  /** 回车或点击“生成确认信息”：把尚未写回的改动写回卡片（信息齐全时服务端据此生成确认信息）。 */
  async function save(event: FormEvent) {
    event.preventDefault();
    if (disabled || busy || !canSave) return;
    if ((newPhone && !phoneComplete(phone)) || (newCard && !cardComplete(card))) {
      setError('请填写完整的收款手机号或银行卡号。'); return;
    }
    if (executionMode === 'scheduled' && !scheduleValid(scheduledAt)) {
      setError('定时执行时间必须晚于当前时间'); return;
    }
    setBusy(true); setError(''); setNotice('');
    try {
      await persist();
      const updated = await refresh();
      const current = updated.transfer_tasks.find(item => item.chat_task_id === task.chat_task_id);
      const key = planKey(current?.task);
      if (key && !current?.card.missing_fields.length) {
        setSnapshot(null);
        setReviewedPlan(key);
        setEditingVerification(false);
      } else if (!current?.card.missing_fields.length) {
        setNotice('暂未取得银行确认信息，请重新核对。');
      }
    }
    catch (failure) { setError(errorText(failure)); await refresh().catch(() => {}); }
    finally { setBusy(false); }
  }

  async function choose(optionId: string) {
    if (disabled || busy || !canSave || dirty) return;
    await submit({ select: optionId }, '已选择，请核对卡片中的确认信息。');
  }

  async function confirm() {
    if (!visible || disabled || busy || dirty) return;
    const isCurrent = captureActiveSession();
    if (!isCurrent()) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const latest = await bank.getTask(visible.task_id);
      if (!isCurrent()) return;
      if (latest.state_version !== visible.state_version || latest.plan_version !== visible.plan_version) {
        setSnapshot(latest);
        setNotice('转账计划已更新，请重新核对卡片后再确认。');
        await refresh();
        return;
      }
      let next = await bank.confirmTask(latest, crypto.randomUUID());
      if (!isCurrent()) return;
      if (next.allowed_actions.includes('accept')) {
        setSnapshot(next);
        next = await bank.acceptTask(next, crypto.randomUUID());
      }
      if (!isCurrent()) return;
      setSnapshot(next); setNotice(next.allowed_actions.includes('verify') ? '' : next.message);
      await refresh();
      if (isCurrent() && next.phase === 'FINISHED') onTransferActivity?.();
    } catch (failure) {
      if (!isCurrent()) return;
      setError(errorText(failure));
      const latest = await bank.getTask(visible.task_id).catch(() => null);
      if (!isCurrent()) return;
      if (latest) setSnapshot(latest);
      if (latest?.phase === 'FINISHED') onTransferActivity?.();
      await refresh().catch(() => {});
    } finally { setBusy(false); }
  }

  async function verify(event: FormEvent) {
    event.preventDefault();
    if (!visible || !factor || code.length !== 6 || disabled || busy) return;
    const isCurrent = captureActiveSession();
    if (!isCurrent()) return;
    setBusy(true); setError(''); setNotice('');
    try {
      let next = await bank.getTask(visible.task_id);
      if (!isCurrent()) return;
      if (!next.allowed_actions.includes('verify')) throw new Error('任务状态已变化，请刷新后重试。');
      if (next.state_version !== visible.state_version || next.plan_version !== visible.plan_version) {
        setSnapshot(next); setNotice('转账计划已更新，请核对后重新验证。');
        await refresh();
        return;
      }
      next = await bank.verifyTask(next, crypto.randomUUID(), code, factor);
      if (!isCurrent()) return;
      setSnapshot(next); setCode('');
      if (next.allowed_actions.includes('accept')) next = await bank.acceptTask(next, crypto.randomUUID());
      if (!isCurrent()) return;
      setSnapshot(next); setNotice(next.message);
      await refresh();
      if (isCurrent() && next.phase === 'FINISHED') onTransferActivity?.();
    } catch (failure) {
      if (!isCurrent()) return;
      setError(errorText(failure));
      const latest = await bank.getTask(visible.task_id).catch(() => null);
      if (isCurrent() && latest) {
        setSnapshot(latest);
        if (!latest.allowed_actions.includes('verify')) setCode('');
        if (latest.phase === 'FINISHED') onTransferActivity?.();
      }
    } finally { setBusy(false); }
  }

  async function continueTransfer(action: 'accept' | 'reconcile') {
    if (!visible || disabled || busy) return;
    const isCurrent = captureActiveSession();
    if (!isCurrent()) return;
    setBusy(true); setError('');
    try {
      const latest = await bank.getTask(visible.task_id);
      if (!isCurrent()) return;
      const changed = latest.state_version !== visible.state_version || latest.plan_version !== visible.plan_version;
      if (!latest.allowed_actions.includes(action) || (action === 'accept' && changed)) {
        setSnapshot(latest);
        setNotice(action === 'accept' && changed ? '转账计划已更新，请重新核对后继续提交。' : latest.message);
        await refresh();
        return;
      }
      const next = await (action === 'accept' ? bank.acceptTask : bank.reconcileTask)(latest, crypto.randomUUID());
      if (!isCurrent()) return;
      setSnapshot(next); setNotice(next.message); await refresh();
      if (isCurrent() && next.phase === 'FINISHED') onTransferActivity?.();
    } catch (failure) {
      if (!isCurrent()) return;
      setError(errorText(failure));
      const latest = await bank.getTask(visible.task_id).catch(() => null);
      if (!isCurrent()) return;
      if (latest) setSnapshot(latest);
      if (latest?.phase === 'FINISHED') onTransferActivity?.();
    }
    finally { setBusy(false); }
  }

  const stage = showForm ? '填写信息' : verifying ? '待身份验证' : succeeded ? '已完成' : scheduled ? '已预约' :
    ended ? '已结束' : visible?.allowed_actions.includes('confirm') ? '待本人确认' : '转账进度';
  const reviewStatus = transferReviewStatus(visible);
  // 银行核验失败与同名候选仍需说明，不能当成空输入框处理。
  const resolutionMessages = view.missing_fields.filter(field => !inlineRequirements.has(field));
  return <article className="card nova-transfer-card nova-transfer-draft" aria-label={`转账任务：${view.fields.recipient || '待填写收款人'}`}>
    <span className={'nova-wire-status'+(showForm?' is-editing':'')}>{stage}</span>
    {reviewStatus && !verifying && <p className="hint">{reviewStatus}</p>}
    {showForm &&
      <form onSubmit={event => void save(event)} className="nova-transfer-form">
      <label className="nova-wire-amount"><span>{missingAmount && missingMark}转账金额（人民币）</span>
        <span className="nova-wire-amount-input"><span aria-hidden="true">¥</span>
          <input value={amount} aria-label="金额（人民币元）" aria-invalid={missingAmount || undefined} inputMode="decimal" maxLength={30} disabled={readOnly}
            onChange={event => setAmount(event.target.value)} onBlur={() => autosave()} placeholder="请填写转账金额" />
        </span>
      </label>
      <section className="nova-wire-recipient" aria-label="收款信息">
        <h4>收款信息</h4>
        <label><span>{missingRecipient && missingMark}收款人户名或备注名</span><input value={recipient} maxLength={100} disabled={readOnly}
          aria-invalid={missingRecipient || undefined} onChange={event => setRecipient(event.target.value)} onBlur={() => autosave()} placeholder="请填写收款人户名或备注名" /></label>
        <div className="nova-wire-columns">
          <ContactNumber id={recipientId+'-phone'} label="收款人手机号" value={phone} saved={initial.phone}
            disabled={readOnly || newCard} missing={missingPhone} inputMode="tel" placeholder={missingContact ? '请填写手机号（二选一）' : '填写手机号'}
            onChange={value => { setPhone(value); setClearPhone(!value && !!initial.phone); }}
            onBlur={() => autosave()} onClear={() => {
              setPhone(''); setClearPhone(!!initial.phone); autosave({phone:'',clearPhone:!!initial.phone});
            }}/>
          <ContactNumber id={recipientId+'-card'} label="收款人银行卡号" value={card} saved={initial.card}
            disabled={readOnly || newPhone} missing={missingCard} inputMode="numeric" placeholder={missingContact ? '请填写银行卡号（二选一）' : '或填写完整银行卡号'}
            onChange={value => { setCard(value); setClearCard(!value && !!initial.card); }}
            onBlur={() => autosave()} onClear={() => {
              setCard(''); setClearCard(!!initial.card); autosave({card:'',clearCard:!!initial.card});
            }}/>
        </div>
      </section>
      <div className="nova-wire-columns">
        <label><span>{missingPayer && missingMark}付款账户</span><span className="nova-wire-select"><select value={missingPayer ? '' : payer} aria-invalid={missingPayer || undefined} disabled={readOnly} onChange={event => { setPayer(event.target.value); autosave({ payer: event.target.value }); }}>
          <option value="">{missingPayer ? '请选择付款账户' : '自动选择可用账户'}</option>
          {view.options.payer_accounts.map(account => <option key={account.option_id} value={account.option_id}>
            {account.label.replace(/^debit(?= ·)/, '储蓄卡')}{account.available_fen != null ? ` · 可用 ${formatFen(account.available_fen)}` : ''}
          </option>)}
        </select></span></label>
        <label>转账备注（选填）<input value={note} maxLength={256} disabled={readOnly}
          onChange={event => setNote(event.target.value)} onBlur={() => autosave()} placeholder="转账备注" /></label>
      </div>
      <TransferTiming mode={executionMode} onModeChange={mode => { setExecutionMode(mode); autosave({ executionMode: mode }); }}
        scheduledAt={scheduledAt} onScheduledAtChange={value => { setScheduledAt(value); autosave({ scheduledAt: value }); }}
        schedulePlaceholder="请填写转账时间"
        disabled={disabled || busy || !canSave} required />
      {canSave && <button type="submit" disabled={disabled || busy}>生成确认信息</button>}
      {saving && <p className="hint" role="status">正在保存到卡片…</p>}
      {phone !== initial.phone && !!phone && !phoneComplete(phone) && <p className="hint">手机号输完整后才会保存到卡片</p>}
      {card !== initial.card && !!card && !cardComplete(card) && <p className="hint">银行卡号输完整后才会保存到卡片</p>}
    </form>}
    {showForm && resolutionMessages.map(message => <p key={message} className="hint">{message}</p>)}
    {showForm && !verifying && view.options.candidates.length > 0 && <div className="nova-transfer-candidates" role="group" aria-label="候选账户">
      <p>请选择一个账户{dirty ? '（请先保存或撤销上方修改）' : ''}，也可以在对话中告诉 NOVA：</p>
      {view.options.candidates.map(candidate => <button type="button" className="secondary" key={candidate.option_id}
        disabled={disabled || busy || !canSave || dirty} onClick={() => void choose(candidate.option_id)}>{candidate.label}</button>)}
    </div>}
    {visible?.confirmation_card && !showForm && <NovaTransferReview task={visible} />}
    <div className="nova-transfer-actions">
      {!showForm && canSave && visible?.confirmation_card && <button type="button" className="secondary" disabled={disabled || busy}
        onClick={() => { setReviewedPlan(null); setEditingVerification(verifying); setCode(''); setNotice(''); }}>修改</button>}
      {!showForm && visible?.confirmation_card && visible.allowed_actions.includes('confirm') && <button type="button" disabled={disabled || busy || dirty}
        onClick={() => void confirm()}>{visible.scheduled_at ? '确认定时转账' : '确认转账'}</button>}
      {visible?.allowed_actions.includes('accept') && <button type="button" disabled={disabled || busy || dirty}
        onClick={() => void continueTransfer('accept')}>继续提交转账</button>}
      {visible?.allowed_actions.includes('reconcile') && <button type="button" disabled={disabled || busy}
        onClick={() => void continueTransfer('reconcile')}>核对银行结果</button>}
    </div>
    {visible && verifying && !showForm && <form ref={verificationPanel} className="nova-transfer-verify" onSubmit={event => void verify(event)}>
      <strong>身份验证</strong><SecondFactor purpose="transfer" referenceId={visible.task_id} factor={factor} onChange={setFactor} onCode={setCode} disabled={disabled || busy} />
      <input aria-label="转账验证码" inputMode="numeric" autoComplete="one-time-code" maxLength={6}
        value={code} disabled={disabled || busy} onChange={event => setCode(event.target.value.replace(/\D/g, '').slice(0, 6))} placeholder="6 位验证码" />
      <button type="submit" disabled={disabled || busy || !factor || code.length !== 6}>{visible.scheduled_at ? '验证并安排定时转账' : '验证并执行'}</button>
    </form>}
    {notice && <p className="hint" role="status">{notice}</p>}
    {(error || editor.error) && <p className="nova-error" role="alert">{error || editor.error}</p>}
  </article>;
}

function ContactNumber({id,label,value,saved,disabled,missing,inputMode,placeholder,onChange,onBlur,onClear}: {
  id:string; label:string; value:string; saved:string; disabled:boolean; inputMode:'tel'|'numeric';
  missing:boolean; placeholder:string; onChange:(value:string)=>void; onBlur:()=>void; onClear:()=>void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return <div className="nova-transfer-contact">
    <label htmlFor={id}><span>{missing && missingMark}{label}</span></label>
    <div className="nova-wire-number">
      <input id={id} ref={input} value={value} aria-invalid={missing || undefined} inputMode={inputMode} autoComplete="off" maxLength={32}
        placeholder={placeholder} disabled={disabled} onFocus={event => { if (value && value === saved) event.target.select(); }}
        onChange={event => onChange(event.target.value)} onBlur={onBlur}/>
      {value && !disabled && <button type="button" aria-label={'清空'+label} onMouseDown={event => event.preventDefault()}
        onClick={() => { onClear(); input.current?.focus(); }}><span aria-hidden="true">×</span></button>}
    </div>
  </div>;
}
