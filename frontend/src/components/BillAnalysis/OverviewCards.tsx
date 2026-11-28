import { useEffect, useState } from 'react';
import * as bills from '../../services/bills';
import { anomalyGroups, anomalyPriority, labels, money, signedMoney } from './presentation';

const budgetPriority: Record<string, number> = {exceeded: 0, projected_exceeded: 1, warning: 2, ok: 3};

function BudgetConclusion({query, revision, onOpen}: {
  query: bills.BillQuery; revision: number; onOpen: (month: string, item?: bills.BudgetItem) => void;
}) {
  const {date, category, account_id} = query;
  const [items, setItems] = useState<bills.BudgetItem[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    setItems(null);
    setFailed(false);
    bills.budgets(date).then(data => {
      if (live) setItems(data.items);
    }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [date, revision]);
  const budgets = (items ?? []).filter(item =>
    item.active && (item.account_id ?? null) === (account_id ?? null) && (!category || item.category === category),
  ).sort((a,b) => (budgetPriority[a.status] ?? 4) - (budgetPriority[b.status] ?? 4) || b.usage_percent - a.usage_percent);
  const first = budgets[0];
  const name = first?.category ? labels[first.category] : '总预算';
  const statusText: Record<string, string> = {
    projected_exceeded: `${name}预计超支`,
    warning: `${name}接近上限`,
    ok: '当前未触发预警',
  };
  const status = first && (first.status === 'exceeded'
    ? `${name}超支 ${money(-first.remaining_fen)}` : statusText[first.status]);
  return <article className={`bill-conclusion${first?.status === 'exceeded' ? ' bill-conclusion--attention' : ''}`}>
    <h3>月度预算</h3>
    <strong>{status ?? (failed ? '预算暂不可用' : items ? '此范围暂无启用预算' : '正在读取预算…')}</strong>
    {first && <p>{name}已用 {first.usage_percent}% · {money(first.spent_fen)} / {money(first.amount_fen)}</p>}
    {query.tag_id && <p>预算按设定范围统计，不按标签筛选。</p>}
    <button type="button" className="text-button" onClick={() => onOpen(date, first)}>查看预算</button>
  </article>;
}

export default function OverviewCards({result, revision, onTransactions, onBudget, onAnomaly}: {
  result: bills.BillAnalysis;
  revision: number;
  onTransactions: () => void;
  onBudget: (month: string, item?: bills.BudgetItem) => void;
  onAnomaly: (item?: bills.Anomaly) => void;
}) {
  const {totals, query} = result;
  const pending = result.anomalies.filter(item => item.review_status === 'pending');
  const first = anomalyGroups.flatMap(([priority]) => pending.filter(item => anomalyPriority(item) === priority))[0];
  const comparison = result.partial ? '上期同期' : '上期';
  return <div className="bill-conclusions">
    <article className="bill-conclusion bill-conclusion--primary">
      <h3>本期净消费</h3>
      <strong>{money(totals.net_consumption_fen)}</strong>
      <p>消费原额 {money(totals.consumption_fen)} · 退款 {money(totals.refund_fen)}</p>
      <p>消费原额较{comparison} {signedMoney(result.change_fen)}
        {result.change_percent !== null && `（${result.change_percent > 0 ? '+' : ''}${result.change_percent.toFixed(2)}%）`}</p>
      <button type="button" className="text-button" onClick={onTransactions}>查看报告明细</button>
    </article>
    {query.period === 'month' && <BudgetConclusion
      key={query.date} query={query} revision={revision} onOpen={onBudget} />}
    <article className="bill-conclusion">
      <h3>待核对事项</h3>
      <strong>{pending.length ? `${pending.length} 项待核对` : '暂无待核对事项'}</strong>
      {first && <p>{first.merchant_name && `${first.merchant_name} · `}{first.title}</p>}
      <button type="button" className="text-button" onClick={() => onAnomaly(first)}>前往异常核对</button>
    </article>
  </div>;
}
