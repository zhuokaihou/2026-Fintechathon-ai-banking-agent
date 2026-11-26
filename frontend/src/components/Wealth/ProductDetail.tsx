import { useEffect, useRef, useState } from 'react';
import * as w from '../../services/wealth';
import HelpTooltip from '../HelpTooltip';
import Modal from '../Modal';
import NavPerformanceChart from './NavPerformanceChart';
import {useWealthChoices} from './formOptions';
import { oneYearSharpe, type SavedSharpe } from './oneYearSharpe';

type Period = '1m' | '3m' | '1y';
interface ProductChart {
  points: { date: string; nav: string }[];
  window_start: string | null;
  window_end: string | null;
  notice: string;
  quality_flags: string[];
  simulation?: boolean;
  metrics: Partial<Record<string, { value_percent: string | null; reason: string | null }>>;
}
export interface ProductDetailData {
  risk_source_kind?: string | null;
  name: string;
  product_id: string;
  product_version: number;
  identity: string;
  underlying_source_kind?: 'real' | 'simulated';
  one_year_sharpe?: SavedSharpe | null;
  category?: string;
  risk_level?: number | null;
  latest_nav?: { nav: string; date: string };
  as_of: string;
  source?: string | { url?: string; title?: string };
  rules?: {
    min_amount_fen?: number | null;
    holding_days?: number | null;
    purchase_fee_rate?: string | null;
    sales_service_fee_rate?: string | null;
    redeem_fee_bands?: { days_lt: number; rate: string }[] | null;
    quick_redemption?: { start: string; end: string; daily_limit_fen: number; window: string };
  };
  execution_price?: { value: string; date: string; source: string };
  simulated_unit_price?: string;
  chart: ProductChart | null;
  charts?: Record<Period, ProductChart | null>;
}

export type ProductDetailLoader = (productId: string, period: string, productVersion?: number) => Promise<ProductDetailData>;
const bankDetail: ProductDetailLoader = (productId, period, version) => w.get<ProductDetailData>(`/products/${encodeURIComponent(productId)}/detail?period=${period}${version ? `&product_version=${version}` : ''}`);
const metrics = [
  ['nav_change', '净值涨跌幅', '相对期初单位净值的变化，未计现金分红。'],
  ['max_drawdown', '最大回撤', '区间内从高点到随后低点的最大跌幅。'],
  ['volatility', '简单年化波动率', '按每年 252 个交易日折算，至少需要 20 个有效日收益。'],
] as const;
const missingReasons: Record<string, string> = {
  AT_LEAST_TWO_OBSERVATIONS: '净值点不足',
  AT_LEAST_TWENTY_RETURNS: '日收益样本不足',
  DATA_QUALITY_REVIEW_REQUIRED: '数据待核对',
};
const categories: Record<string, string> = { cash_management: '活钱', stable: '稳健', growth: '进取', cash: '活钱', bond: '债券', mixed: '混合', equity: '权益', index: '指数' };
const feeRate = (value: string | null | undefined) => value == null ? '未提供' : `${(Number(value) * 100).toLocaleString('zh-CN', { maximumFractionDigits: 4 })}%`;
const openEndedFeeBand = 1_000_000;

export default function ProductDetail({ productId, productVersion, productName, onClose, loadDetail = bankDetail, chartPeriod, onChartPeriod, inline = false }: {
  productId: string; productVersion?: number; productName?: string; onClose: () => void; loadDetail?: ProductDetailLoader;
  chartPeriod?: Period; onChartPeriod?: (period: Period) => void;
  /** 聊天中的产品详情卡：资料与净值图直接显示在卡内，不弹出浮层。 */
  inline?: boolean;
}) {
  const periods = useWealthChoices('chart_period').map(choice => [choice.value as Period, choice.label] as const);
  const [localPeriod, setLocalPeriod] = useState<Period>(chartPeriod ?? '1y');
  const period = onChartPeriod ? chartPeriod ?? localPeriod : localPeriod;
  const setPeriod = onChartPeriod ?? setLocalPeriod;
  const [snapshot, setSnapshot] = useState<{ scope: string; data: ProductDetailData } | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const inFlight = useRef<{ scope: string; loader: ProductDetailLoader; promise: Promise<ProductDetailData> } | null>(null);
  const scope = JSON.stringify([productId, productVersion]);
  const detail = snapshot?.scope === scope ? snapshot.data : null;

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    if (inFlight.current?.scope !== scope || inFlight.current.loader !== loadDetail) {
      const promise = loadDetail(productId, '1y', productVersion);
      inFlight.current = { scope, loader: loadDetail, promise };
    }
    const request = inFlight.current;
    request.promise
      .then(data => { if (active) setSnapshot({ scope, data }); })
      .catch(() => { if (active) setError(inline ? '暂时无法读取该版本详情，请稍后重试。' : '暂时无法读取该版本详情，请关闭后重试。'); })
      .finally(() => {
        if (inFlight.current === request) inFlight.current = null;
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [productId, productVersion, loadDetail, scope]);

  const activeChart = detail?.charts ? detail.charts[period] : period === '1y' ? detail?.chart : null;
  const rules = detail?.rules;
  const quickRedemption = rules?.quick_redemption;
  const nav = detail?.latest_nav;
  const price = detail?.execution_price;
  const reference = detail?.source;
  const referenceUrl = typeof reference === 'string' ? reference : reference?.url;
  const feeBands = rules?.redeem_fee_bands;
  const flatRedemptionRate = feeBands?.length && feeBands.every(band => Number(band.rate) === 0) ? '0'
    : feeBands?.length === 1 && feeBands[0].days_lt === openEndedFeeBand ? feeBands[0].rate : undefined;
  const sharpe = detail?.underlying_source_kind === 'real'
    ? oneYearSharpe(detail.one_year_sharpe) : undefined;
  return <Modal className={inline ? 'wealth-detail-inline' : 'wealth-modal'} scope="wealth wealth-page" onDismiss={onClose} inline={inline}>
    <section role={inline ? 'region' : 'dialog'} aria-modal={inline ? undefined : true} aria-label="产品详情" className="card wealth-detail">
      <header className="wealth-detail-heading">
        <h3>{detail?.name || productName || '产品详情'}</h3>
      </header>
      <span className="returns-refresh-status" role="status">{loading && detail ? '正在更新资料…' : ''}</span>
      {error && <p role="alert">{error}</p>}
      {!detail && !error && <p>正在读取产品资料…</p>}
      {detail && <>
        <p className="wealth-detail-category">{categories[detail.category || ''] || '类别待核对'} · 风险 {detail.risk_level ? `R${detail.risk_level}` : '待核对'}</p>
        <dl className="wealth-detail-facts">
          {(nav || price) && <div>
            <dt>{price ? '参考净值' : '已发布净值'}</dt>
            <dd>{price?.value ?? nav?.nav}<small>{price?.date ?? nav?.date}</small></dd>
          </div>}
          {!nav && !price && detail.simulated_unit_price && <div><dt>模拟计价</dt><dd>{detail.simulated_unit_price} 元／份</dd></div>}
          <div><dt>起购金额</dt><dd>{w.money(rules?.min_amount_fen)}</dd></div>
          <div><dt>最低持有期</dt><dd>{rules?.holding_days == null ? '待核对' : `${rules.holding_days} 天`}</dd></div>
          <div><dt>赎回到账</dt><dd>成交后即时到账</dd></div>
        </dl>
        <div className="wealth-detail-terms">
          <div className="wealth-detail-fees">
            <span>申购费率 {feeRate(rules?.purchase_fee_rate)}</span>
            <span>销售服务费率 {feeRate(rules?.sales_service_fee_rate)}</span>
            {feeBands?.length && flatRedemptionRate === undefined ? <details className="wealth-redemption-fees">
              <summary>赎回费率按持有期计费</summary>
              <ul>{feeBands.map((band, index) => {
                const from = feeBands[index - 1]?.days_lt;
                const range = band.days_lt === openEndedFeeBand
                  ? (from === undefined ? '任意持有期' : `持有满 ${from} 天`)
                  : (from === undefined ? `持有不满 ${band.days_lt} 天` : `持有满 ${from} 天且不满 ${band.days_lt} 天`);
                return <li key={band.days_lt}>{range} · {feeRate(band.rate)}</li>;
              })}</ul>
            </details> : <span>赎回费率 {feeRate(flatRedemptionRate)}</span>}
            {referenceUrl && <a href={referenceUrl} target="_blank" rel="noreferrer"
              aria-label={typeof reference === 'object' && reference.title ? `产品资料：${reference.title}` : undefined}>产品资料 ↗</a>}
          </div>
          {quickRedemption && <p>赎回时段 北京时间 {quickRedemption.start}—{quickRedemption.end}（{quickRedemption.window === 'trading_day' ? '交易日' : '自然日'}），每日限额 {w.money(quickRedemption.daily_limit_fen)}。成交后不可撤回。</p>}
          <p>投资可能损失本金。</p>
        </div>
        <section className="wealth-detail-performance" aria-label="净值走势">
          <div className="wealth-detail-period" role="group" aria-label="净值观察范围">
            {periods.map(([key, label]) => <button type="button" key={key} className="secondary" disabled={!detail.charts && key !== '1y'} aria-pressed={period === key} onClick={() => setPeriod(key)}>{label}</button>)}
          </div>
          {activeChart && activeChart.points.length >= 2 ? <>
            <p className="wealth-detail-window">{activeChart.window_start} — {activeChart.window_end}{activeChart.simulation ? ' · 模拟净值' : ''}</p>
            <NavPerformanceChart key={period} points={activeChart.points} />
          </> : <p className="wealth-detail-empty">该区间暂无足够的净值记录。</p>}
          <div className="wealth-metric-grid">
            {metrics.map(([key, label, explanation]) => {
              const metric = activeChart?.metrics[key];
              const value = metric?.value_percent;
              return <article key={key}>
                <div className="wealth-metric-label"><strong>{label}</strong><HelpTooltip label={`${label}说明`} text={explanation} /></div>
                <p>{value == null ? '—' : `${value}%`}</p>
                {value == null && metric?.reason && <small>{missingReasons[metric.reason] ?? '资料不足'}</small>}
              </article>;
            })}
            <article><strong>近一年夏普比率</strong><p>{sharpe?.toFixed(2) ?? '—'}</p></article>
          </div>
          {!!activeChart?.quality_flags.length && <p className="wealth-detail-window">该区间有净值记录待核对。</p>}
        </section>
      </>}
    </section>
  </Modal>;
}
