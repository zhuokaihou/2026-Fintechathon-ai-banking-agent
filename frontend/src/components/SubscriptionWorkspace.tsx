import { useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import type { Subscription } from '../services/bank';
import { beijingTime } from '../utils/time';
import { formatFen } from '../utils/money';
import { focusWorkspaceTarget } from '../utils/workspaceFocus';

type Props = {
  subscriptions: Subscription[]; loading: boolean; error: string; onRetry: () => void;
  focusId?: string; focusEnabled: boolean; onFocused: () => void;
  renderSubscription: (subscription: Subscription, highlighted: boolean) => ReactNode;
};
const dateOf = (value: string) => beijingTime(value).slice(0, 10);
const monthLabel = (month: string) => `${Number(month.slice(0, 4))}年${Number(month.slice(5))}月`;

/** A card-local confirmation surface; the original face keeps the card's dimensions. */
export function SubscriptionConfirmation({ children, label, returnFocusLabel, busy, onBack }: {
  children: ReactNode; label: string; returnFocusLabel: string; busy: boolean; onBack: () => void;
}) {
  const surface = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previous = Array.from(surface.current?.closest('li')?.querySelectorAll<HTMLButtonElement>('.subscription-face button') ?? [])
      .find(button => button.textContent === returnFocusLabel);
    (surface.current?.querySelector<HTMLElement>('button:not(:disabled)') ?? surface.current)?.focus({ preventScroll: true });
    return () => { if (previous?.isConnected) previous.focus({ preventScroll: true }); };
  }, [returnFocusLabel]);
  useEffect(() => {
    const current = surface.current;
    if (!busy && current && current === document.activeElement) current.querySelector<HTMLElement>('button:not(:disabled)')?.focus({ preventScroll: true });
  }, [busy]);
  return <div ref={surface} className="subscription-confirmation-overlay" role="group" aria-label={label} aria-busy={busy} tabIndex={-1}
    onKeyDown={event => { if (event.key === 'Escape' && !busy) { event.preventDefault(); onBack(); } }}>
    {children}
  </div>;
}

export default function SubscriptionWorkspace({ subscriptions, loading, error, onRetry, focusId, focusEnabled, onFocused, renderSubscription }: Props) {
  const today = dateOf(new Date().toISOString());
  const [month, setMonth] = useState(today.slice(0, 7));
  const [selected, setSelected] = useState('');
  const [query, setQuery] = useState('');
  const [account, setAccount] = useState('');
  const [status, setStatus] = useState('ACTIVE');
  const [sort, setSort] = useState('date');
  const active = subscriptions.filter(item => item.status === 'ACTIVE');
  const monthly = active.filter(item => item.billing_cycle === 'MONTHLY' && item.currency === 'CNY').reduce((sum, item) => sum + item.amount_fen, 0);
  const accounts = Array.from(new Map(subscriptions.map(item => [item.debit_account_id, item.debit_account_label])).entries());
  const matches = subscriptions.filter(item => item.merchant_name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()) && (!account || item.debit_account_id === account) && (!status || item.status === status));
  const visible = [...matches].sort((a, b) => Number(a.status !== 'ACTIVE') - Number(b.status !== 'ACTIVE')
    || (sort === 'amount' ? b.amount_fen - a.amount_fen : Date.parse(a.next_charge_at) - Date.parse(b.next_charge_at))
    || a.subscription_id.localeCompare(b.subscription_id));
  const calendarItems = matches.filter(item => item.status === 'ACTIVE');
  const selectedItems = visible.filter(item => item.status === 'ACTIVE' && dateOf(item.next_charge_at) === selected);
  const days = useMemo(() => {
    const [year, number] = month.split('-').map(Number);
    const first = new Date(Date.UTC(year, number - 1, 1));
    const offset = (first.getUTCDay() + 6) % 7;
    return Array.from({ length: 42 }, (_, index) => new Date(Date.UTC(year, number - 1, 1 - offset + index)).toISOString().slice(0, 10));
  }, [month]);
  const reset = () => { setQuery(''); setAccount(''); setStatus('ACTIVE'); setSort('date'); setSelected(''); };
  useEffect(() => {
    if (!focusId) return;
    setQuery(''); setAccount(''); setStatus(''); setSelected('');
  }, [focusId]);
  useEffect(() => {
    if (!focusId || !focusEnabled || loading) return;
    const row = document.getElementById('subscription-' + focusId);
    if (row && focusWorkspaceTarget(row.querySelector<HTMLElement>('.subscription-confirmation-overlay') ?? row)) onFocused();
  }, [focusId, focusEnabled, loading, query, account, status, subscriptions, onFocused]);
  function moveMonth(offset: number) {
    const [year, number] = month.split('-').map(Number);
    setMonth(new Date(Date.UTC(year, number - 1 + offset, 1)).toISOString().slice(0, 7)); setSelected('');
  }
  function chooseDate(day: string) {
    setSelected(day); setMonth(day.slice(0, 7));
  }
  return <section className="subscription-workspace" aria-label="订阅管理">
    <div className="subscription-overview">
      <div className="subscription-metrics">
        <div><span>生效订阅</span><strong>{loading && !subscriptions.length ? '—' : active.length}<small>项</small></strong></div>
        <div><span>每月计划扣除费用</span><strong>{loading && !subscriptions.length ? '—' : formatFen(monthly)}</strong></div>
      </div>
      <div className="subscription-calendar" aria-label="订阅扣费月历">
        <div className="subscription-calendar-heading"><button aria-label="上个月" onClick={() => moveMonth(-1)}>‹</button><strong>{monthLabel(month)}</strong><button aria-label="下个月" onClick={() => moveMonth(1)}>›</button><button className="subscription-current-month" onClick={() => { setMonth(today.slice(0, 7)); setSelected(''); }}>本月</button></div>
        <div className="subscription-weekdays">{['一', '二', '三', '四', '五', '六', '日'].map(day => <span key={day}>{day}</span>)}</div>
        <div className="subscription-days">{days.map(day => {
          const items = calendarItems.filter(item => dateOf(item.next_charge_at) === day);
          return <button key={day} className={`${day.slice(0, 7) !== month ? 'outside' : ''} ${items.length ? 'has-charge' : ''} ${day === selected ? 'selected' : ''} ${day === today ? 'today' : ''}`} aria-pressed={day === selected} aria-label={`${day}，${items.length}项计划扣费`} aria-controls="subscription-day-preview" onClick={() => chooseDate(day)}>{Number(day.slice(8))}{items.length > 0 && <i />}</button>;
        })}</div>
        <div id="subscription-day-preview" className="subscription-day-preview" role="region" aria-label="当天扣费项目" aria-live="polite">
          {selected ? <>
            <div className="subscription-day-heading"><strong>{selected}</strong><span>{selectedItems.length} 项扣费</span></div>
            {selectedItems.length ? <ul>{selectedItems.map(item => <li key={item.subscription_id}><span>{item.merchant_name}</span><strong>{formatFen(item.amount_fen)}</strong></li>)}</ul>
              : <p>当天没有计划扣费</p>}
          </> : <p className="subscription-day-placeholder">点击日期查看扣费项目</p>}
        </div>
      </div>
    </div>
    <div className="subscription-filters" role="search" aria-label="筛选订阅">
      <label className="subscription-search"><span>搜索商户</span><input type="search" placeholder="搜索商户名称" value={query} onChange={event => { setQuery(event.target.value); setSelected(''); }} /></label>
      <label><span>扣费账户</span><select value={account} onChange={event => { setAccount(event.target.value); setSelected(''); }}><option value="">全部账户</option>{accounts.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label><span>订阅状态</span><select value={status} onChange={event => { setStatus(event.target.value); setSelected(''); }}><option value="ACTIVE">生效中</option><option value="CANCELLED">已取消</option><option value="">全部</option></select></label>
      <label><span>排序</span><select value={sort} onChange={event => setSort(event.target.value)}><option value="date">下一次扣费</option><option value="amount">月费从高到低</option></select></label>
      <button className="secondary" onClick={reset}>重置</button>
    </div>
    {error && <p className="subscription-notice" role="alert">{error} <button className="secondary" onClick={onRetry}>重试</button></p>}
    <div className="subscription-results" role="status">{loading ? '正在更新订阅…' : `共 ${visible.length} 项订阅`}{selected && <span> · {selected} · {calendarItems.filter(item => dateOf(item.next_charge_at) === selected).length} 项计划扣费</span>}</div>
    {loading && !subscriptions.length ? <p>正在读取订阅…</p> : visible.length ? <ul className="subscription-grid">{visible.map(item => renderSubscription(item, item.status === 'ACTIVE' && dateOf(item.next_charge_at) === selected))}</ul> : <div className="subscription-empty"><strong>{subscriptions.length ? '没有匹配的订阅' : '暂无订阅'}</strong><button className="secondary" onClick={reset}>重置筛选</button></div>}
  </section>;
}
