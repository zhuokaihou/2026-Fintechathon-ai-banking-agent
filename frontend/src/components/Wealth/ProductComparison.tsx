import Modal from '../Modal';
import { useEffect, useState } from 'react';
import { get, money } from '../../services/wealth';
import type { Product } from '../../services/wealth';

export interface ProductComparisonRow {
  product_id: string; name: string; share_class: string | null; product_version: number;
  product_risk_level: number | null; min_amount_fen: number | null;
  purchase_fee_rate: string | null; sales_service_fee_rate: string | null;
  redemption_fee_rules: string | null; performance_label: string; performance_value: string; performance_dates: string;
}
export type ComparisonLoader = (ids: string[]) => Promise<ProductComparisonRow[]>;
const rate = (value: string | null) => value == null ? '未提供' : `${(Number(value) * 100).toLocaleString('zh-CN', { maximumFractionDigits: 4 })}%`;
const bankComparison: ComparisonLoader = async ids => {
  const rows = await get<Product[]>(`/compare?product_ids=${encodeURIComponent(ids.join(','))}`);
  return comparisonRows(rows);
};

export function comparisonRows(rows:Product[]):ProductComparisonRow[]{
  return rows.map(row => ({ product_id: row.product_id, name: row.name, share_class: null, product_version: row.version,
    product_risk_level: row.product_risk_level, min_amount_fen: row.rules.min_amount_fen,
    purchase_fee_rate: row.rules.purchase_fee_rate, sales_service_fee_rate: row.rules.sales_service_fee_rate??null, redemption_fee_rules: row.rules.redeem_fee_bands?.length && row.rules.redeem_fee_bands.every(r=>Number(r.rate)===0)?'赎回费率 0%':row.disclosure.fees,
    performance_label: '近一年业绩', performance_value: '此接口未提供，详见产品资料', performance_dates: '日期未提供' }));
}

export default function ProductComparison({ products, onClose, loadComparison = bankComparison }: {
  products: { product_id: string; name: string }[]; onClose: () => void; loadComparison?: ComparisonLoader;
}) {
  const [ids, setIds] = useState<string[]>(products.length <= 4 ? products.map(product => product.product_id) : []);
  const [comparison, setComparison] = useState<{ids:string[];rows:ProductComparisonRow[]}|null>(null);
  const canCompare=ids.length>=2&&ids.length<=4;
  const rows=canCompare?comparison?.rows??[]:[];
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const showingPrevious=!!comparison&&canCompare&&(comparison.ids!==ids||!!error);
  useEffect(() => { let live = true; setError('');
    if (!canCompare) { setBusy(false); return; }
    setBusy(true);
    loadComparison(ids).then(value => { if (live) setComparison({ids,rows:value}); }).catch(() => { if (live) setError('比较资料暂不可用，请重新选择或稍后重试。'); })
      .finally(() => { if (live) setBusy(false); });
    return () => { live = false; };
  }, [ids, loadComparison, canCompare]);
  return <Modal className="wealth-modal" scope="wealth wealth-page" onDismiss={onClose} dismissLabel="关闭比较"><section role="dialog" aria-modal="true" aria-label="产品比较" className="card picker-comparison">
    <div className="consumer-card-head"><h2>比较具体份额</h2><span className="returns-refresh-status" role="status">{busy?'正在更新比较…':showingPrevious?'上次比较结果':''}</span></div>
    <p>选择 2—4 只产品进行比较。</p>
    <div className="picker-compare-options">{products.map(product => <label key={product.product_id}><input type="checkbox" checked={ids.includes(product.product_id)} disabled={!ids.includes(product.product_id) && ids.length >= 4} onChange={event => {const checked=event.target.checked;setIds(current=>checked?(current.includes(product.product_id)||current.length>=4?current:[...current,product.product_id]):current.filter(id=>id!==product.product_id));}} />{product.name}</label>)}</div>
    {ids.length < 2 && <p>请至少选择两只产品。</p>}{error && <p role="alert">{error}</p>}
    {!!rows.length && <div className="wealth-table"><table aria-label="所选产品比较"><thead><tr><th>产品／份额</th><th>风险／起购</th><th>费率</th></tr></thead><tbody>{rows.map(row => <tr key={row.product_id}>
      <td><strong>{row.name}</strong><small>{row.share_class ? `${row.share_class}类` : '产品份额'}</small></td>
      <td>{row.product_risk_level == null ? '风险未提供' : `R${row.product_risk_level}`}<small>起购 {money(row.min_amount_fen)}</small></td>
      <td>申购 {rate(row.purchase_fee_rate)}<small>销售服务 {rate(row.sales_service_fee_rate)}</small><small>{row.redemption_fee_rules || '赎回费规则未提供'}</small></td>
    </tr>)}</tbody></table></div>}
    {!!rows.length && <p className="consumer-note">费用以交易确认页为准。投资可能损失本金。</p>}
  </section></Modal>;
}
