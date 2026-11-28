import ExplanationPopover from '../ExplanationPopover';
import { FormEvent, type MouseEvent, useEffect, useRef, useState } from 'react';
import ReactECharts from './Chart';
import CashflowTrendChart from './CashflowTrendChart';
import * as echarts from 'echarts/core';
import { BarChart } from 'echarts/charts';
import { categoryColor, labels, money, signedMoney } from './presentation';
import {SaveForecast} from './Decisions';
import {fromBeijingInput} from '../../utils/time';
import * as bills from '../../services/bills';
import type { Account } from '../../services/bank';
import { accountLabel } from '../../utils/customerLabels';
import { TransactionDetail } from './Transactions';

echarts.use([BarChart]);
const time = (s: string) => new Date(s).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
const errorText = (e: unknown) => (e as { response?: { data?: { detail?: { message?: string } } } })?.response?.data?.detail?.message || '读取失败，请重试。';

type OpenEvidence = (tx: bills.Evidence, event: MouseEvent<HTMLButtonElement>) => void;
function Evidence({ current, previous, onOpen, onOpenPrevious }: {
  current: bills.Evidence[]; previous: bills.Evidence[]; onOpen?: OpenEvidence; onOpenPrevious?: OpenEvidence;
}) {
  return <details className="insight-evidence">
    <summary>查看本期与上期流水依据</summary>
    {[{label: '本期', rows: current, action: onOpen}, {label: '上期', rows: previous, action: onOpenPrevious}].map(({label, rows, action}) =>
      <div key={label}><strong>{label}</strong>
        {rows.length === 0 ? <p className="hint">当前对比范围没有对应流水</p> : rows.map(tx =>
          <div className="insight-evidence-row" key={tx.tx_id}>
            <span>{time(tx.timestamp)} · {money(tx.amount_fen)}</span>
            {action && <button type="button" className="text-button" onClick={event => action(tx, event)}>查看{label}交易详情</button>}
          </div>)}
      </div>)}
  </details>;
}

export function ChangeExplanationPanel({result, onCategory, onTransaction}: {
  result: bills.BillAnalysis; onCategory: (category: string) => void;
  onTransaction: (category: string, txId: string) => void;
}) {
  const [category, setCategory] = useState<string>();
  const [expanded, setExpanded] = useState(false);
  const explanation = result.change_explanation;
  const categories = [...result.categories].filter(item => item.amount_fen || item.previous_fen)
    .sort((a, b) => Math.abs(b.change_fen) - Math.abs(a.change_fen));
  const previous = result.partial ? '上期同期' : '上期';
  const drivers = category ? explanation.drivers.filter(item => item.category === category) : explanation.drivers;
  const visible = expanded ? drivers : drivers.slice(0, 3);
  const selectedCategory = categories.find(item => item.category === category);
  const selectCategory = (value?: string) => { setCategory(value); setExpanded(false); };
  const option = {
    animation: false,
    aria: {enabled: true, description: `各消费分类本期与${previous}原额对比。${categories.map(item =>
      `${item.label}本期 ${money(item.amount_fen)}，${previous} ${money(item.previous_fen)}`).join('；')}。`},
    tooltip: {trigger: 'axis', renderMode: 'richText', confine: true, valueFormatter: (value: number) => money(value)},
    grid: {left: 47, right: 30, top: 8, bottom: 33},
    xAxis: {type: 'value', axisLabel: {formatter: (value: number) => `${value / 100}元`, hideOverlap: true}},
    yAxis: {type: 'category', inverse: true, data: categories.map(item => item.label)},
    series: [
      {name: '本期', field: 'amount_fen', opacity: 1},
      {name: previous, field: 'previous_fen', opacity: .32},
    ].map(({name, field, opacity}) => ({
      name, type: 'bar', barMaxWidth: 15,
      data: categories.map(item => ({
        value: field === 'amount_fen' ? item.amount_fen : item.previous_fen,
        itemStyle: {color: categoryColor(item.category), opacity, borderRadius: [0, 4, 4, 0]},
      })),
    })),
  };
  return <section className="bill-enhancement" aria-labelledby="bill-drivers">
      <h3 id="bill-drivers">消费变化追溯</h3>
      {categories.length > 0 && <>
        <div className="bill-comparison-key"><span>消费原额</span><span>深色 本期</span><span>浅色 {previous}</span></div>
        <ReactECharts option={option} style={{height: Math.max(105, categories.length * 39 + 42)}}
          onEvents={{click: ({dataIndex}) => selectCategory(categories[dataIndex]?.category)}} />
        <div className="bill-comparison-categories" aria-label="按分类查看变化依据">
          <button type="button" className="secondary" aria-pressed={!category} onClick={() => selectCategory()}>全部分类</button>
          {categories.map(item => <button type="button" className="secondary" key={item.category}
            aria-pressed={category === item.category} onClick={() => selectCategory(item.category)}>
            <i aria-hidden="true" style={{backgroundColor: categoryColor(item.category)}} />
            {item.label} {signedMoney(item.change_fen)}
          </button>)}
        </div>
      </>}
      <div className="bill-driver-heading">
        <h4>{category ? `${labels[category]}的主要变化` : '主要商户变化'}</h4>
        {category && <button type="button" className="text-button" onClick={() => onCategory(category)}>查看本期{labels[category]}流水</button>}
      </div>
      {selectedCategory && <p>消费原额：本期 {money(selectedCategory.amount_fen)} · {previous} {money(selectedCategory.previous_fen)}</p>}
      {!category && <p>总差额 <strong>{signedMoney(explanation.total_change_fen)}</strong> · 次数变化 {signedMoney(explanation.frequency_effect_fen)} · 平均单笔金额变化 {signedMoney(explanation.unit_amount_effect_fen)} · 本期出现／未出现 {signedMoney(explanation.entry_exit_effect_fen)}</p>}
      {!drivers.length && <p className="hint">同商户同分类金额没有变化，暂无差额需要追溯。</p>}
      {visible.map((driver, i) => <details className="bill-driver" key={JSON.stringify([category, driver.category, driver.merchant])} open={i === 0}>
        <summary>{driver.merchant} · {labels[driver.category]} <strong>{signedMoney(driver.change_fen)}</strong>{driver.new_large_single && <span className="bill-badge">本期新出现单笔大额</span>}</summary>
        <p>本期 {money(driver.current_fen)}／{driver.current_count} 笔；上期 {money(driver.previous_fen)}／{driver.previous_count} 笔。</p><p>{driver.explanation}</p>
        <Evidence current={driver.current_evidence} previous={driver.previous_evidence} onOpen={tx => onTransaction(driver.category, tx.tx_id)} />
      </details>)}
      {drivers.length > 3 && <button type="button" className="text-button" aria-expanded={expanded}
        onClick={() => setExpanded(value => !value)}>{expanded ? '收起其余商户' : `查看其余 ${drivers.length - 3} 个商户变化`}</button>}
      {explanation.notices.length > 0 && <ExplanationPopover label="变化分解说明" wide><ul>{explanation.notices.map(n => <li key={n}>{n}</li>)}</ul></ExplanationPopover>}
  </section>;
}

export function SubscriptionInsightsPanel({result,accounts,onManage,revision,selected,onSelect,onSaved}: {
  result: bills.BillAnalysis; accounts: Account[]; onManage?: (id: string) => void; revision: number;
  selected?: string; onSelect: (id: string | null) => void; onSaved: () => void;
}) {
  const [subscriptionSnapshot, setSubscriptionSnapshot] = useState<{scope:string;data:bills.SubscriptionInsights}|null>(null);
  const {period,date,account_id,tag_id} = result.query;
  const scope = JSON.stringify([period,date,account_id ?? null,tag_id ?? null]);
  const subscriptions = subscriptionSnapshot?.scope === scope ? subscriptionSnapshot.data : null;
  const [subError, setSubError] = useState('');
  const [retry, setRetry] = useState(0);
  const [subBusy, setSubBusy] = useState(false);
  const evidenceButton = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    let active = true;
    setSubError(''); setSubBusy(true);
    bills.subscriptionInsights({period,date,account_id,tag_id})
      .then(data => { if (active) setSubscriptionSnapshot({scope,data}); })
      .catch(e => { if (active) setSubError(errorText(e)); })
      .finally(() => { if (active) setSubBusy(false); });
    return () => { active = false; };
  }, [scope,period,date,account_id,tag_id,revision,retry]);

  const openEvidence: OpenEvidence = (tx, event) => {
    evidenceButton.current = event.currentTarget;
    onSelect(tx.tx_id);
  };
  const closeEvidence = () => {
    onSelect(null);
    evidenceButton.current?.focus();
  };
  return <section className="bill-enhancement" aria-labelledby="bill-subscriptions">
    <div className="bill-scope-caption">
      <span id="bill-subscriptions">按当前账期、账户和标签核对订阅，涵盖所有消费分类。</span>
      <span className="bill-refresh-status" role="status">{subBusy && '正在更新扣费…'}</span>
    </div>
    {subError && <p className="error" role="alert">{subError} <button onClick={() => setRetry(n => n + 1)}>重试</button></p>}
    {selected && <TransactionDetail key={selected} id={selected} anchorId="bill-subscription-transaction"
      open onClose={closeEvidence} revision={revision} onSaved={onSaved}/>}
    {subscriptions && <>
      {subscriptions.items.length === 0 && <p className="bill-empty">未找到此范围的订阅关系或扣费</p>}
      {subscriptions.items.map(item => <article className={`bill-subscription-insight${item.flags.length ? ' needs-review' : ''}`}
        key={`${item.account_id}-${item.merchant}`}>
        <h4>{item.merchant} <small>{accountLabel(item.account_id,accounts)}</small></h4>
        <p>本期实际 {money(item.current_fen)}／{item.current_count} 笔 · 上期实际 {money(item.previous_fen)}／{item.previous_count} 笔 · 当前人民币月费计划 {money(item.configured_monthly_fen)}</p>
        {item.findings?.length ? item.findings.map(finding => <div key={finding.code} className="bill-subscription-finding">
          <p>{finding.explanation}</p>
          {finding.transactions.map(tx => <button type="button" className="text-button" key={tx.tx_id}
            onClick={event => openEvidence(tx,event)} aria-pressed={selected === tx.tx_id}>
            核对 {time(tx.timestamp)} · {money(tx.amount_fen)}
          </button>)}
        </div>) : item.explanations.map(text => <p key={text}>{text}</p>)}
        <Evidence current={item.current_evidence} previous={item.previous_evidence}
          onOpen={openEvidence} onOpenPrevious={openEvidence}/>
        {item.active_subscription_ids.map((id, index) => <button type="button" key={id} className="secondary"
          disabled={!onManage || subBusy || !!subError} onClick={() => onManage?.(id)}>
          核对第 {index + 1} 项订阅
        </button>)}
      </article>)}
      {subscriptions.notices.length > 0 && <ExplanationPopover label="订阅核对说明" wide>
        <ul>{subscriptions.notices.map(notice => <li key={notice}>{notice}</li>)}</ul>
      </ExplanationPopover>}
    </>}
  </section>;
}

export function CashflowPanel({ accountId, revision, onSaved }: { accountId: string | null; revision: number; onSaved?: () => void }) {
  const initial = (): bills.CashflowScenario => ({ days: 30, account_id: accountId, reductions: [], excluded_subscription_ids: [],one_off_events:[] });
  const [draft, setDraft] = useState<bills.CashflowScenario>(initial);
  const [data, setData] = useState<bills.CashflowProjection | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [dailyExpense, setDailyExpense] = useState('');
  const [oneOff,setOneOff]=useState({label:'',at:'',amount:'',direction:'expense'});
  const generation = useRef(0);
  const requestedScenario=useRef<bills.CashflowScenario|null>(null);
  const lastAccount=useRef(accountId);
  const load = async (scenario: bills.CashflowScenario) => {
    const id = ++generation.current;
    requestedScenario.current = scenario;
    setError(''); setBusy(true);
    try { const result = await bills.cashflow(scenario); if (id === generation.current) setData(result); }
    catch (e) { if (id === generation.current) setError(errorText(e)); }
    finally { if (id === generation.current) setBusy(false); }
  };
  useEffect(() => {
    const accountChanged=lastAccount.current!==accountId;lastAccount.current=accountId;
    const scenario = accountChanged ? initial() : requestedScenario.current ?? initial();
    if (accountChanged) { setDraft(scenario); setDailyExpense(''); setData(null); }
    void load(scenario);
    return () => { generation.current++; };
  }, [accountId, revision]);
  const retryLatest = () => {
    const requested = requestedScenario.current;
    void load(requested?.account_id === accountId ? requested : initial());
  };
  const updateReduction = (category: string, percent: number) => setDraft(s => ({ ...s, reductions: [...s.reductions.filter(r => r.category !== category), { category, percent }] }));
  const submit = (e: FormEvent) => { e.preventDefault(); void load(draft); };
  const scenarioKey=(s:bills.CashflowScenario)=>JSON.stringify([s.days,s.account_id,s.extra_daily_spending_fen || 0,s.reductions.filter(r=>r.percent>0).sort((a,b)=>a.category.localeCompare(b.category)),[...s.excluded_subscription_ids].sort(),(s.one_off_events||[]).map(e=>({...e,at:new Date(e.at).toISOString()}))]);
  const visibleData=data?.account_id===accountId?data:null;
  const dirty = visibleData && scenarioKey(draft)!==scenarioKey(visibleData.scenario);
  const applied = visibleData?.scenario;
  const hasAssumptions = applied && (applied.reductions.some(reduction => reduction.percent > 0)
    || !!applied.extra_daily_spending_fen || applied.excluded_subscription_ids.length > 0 || !!applied.one_off_events?.length);
  const model = visibleData?.spending_model;
  const shortfall = hasAssumptions ? visibleData?.timeline.find(point => point.scenario_balance_fen < 0) : undefined;
  const forecast = ([
    ['基准估计', 'baseline_balance_fen'],
    ['假设情景', 'scenario_balance_fen'],
    ['仅已知计划', 'planned_balance_fen'],
    ['历史高支出', 'historical_low_balance_fen'],
    ['历史低支出', 'historical_high_balance_fen'],
  ] as const).filter(([,field]) => model?.has_spending_range !== false || !field.startsWith('historical_')).map(([name, field]) => ({
    name, points: (visibleData?.timeline ?? []).map(point => ({label: point.date, value_fen: point[field]})),
  }));
  const subscriptionEvents = Array.from(new Map((visibleData?.events || []).filter(e => e.source === 'subscription_plan' && e.reference_id).map(e => [e.reference_id!, e])).values());
  return <section className="bill-enhancement cashflow-panel" aria-labelledby="cashflow-title"><h3 id="cashflow-title">未来现金流与情景模拟</h3><p className="hint">从今天起估算储蓄账户的可用现金。</p>
    <form onSubmit={submit}><div className="cashflow-controls"><label>预测天数<select value={draft.days} onChange={e => setDraft(s => ({ ...s, days: Number(e.target.value) }))}><option value={7}>未来7天</option><option value={30}>未来30天</option><option value={62}>未来62天</option></select></label><button disabled={busy}>{busy ? '正在计算…' : '计算情景'}</button><button type="button" className="secondary" disabled={busy} onClick={() => { const s = initial(); setDraft(s); setDailyExpense(''); void load(s); }}>恢复基准</button></div>
      <label>每日额外开销（元）<input type="number" min="0" max="1000000" step="0.01" placeholder="例如 80" value={dailyExpense}
        onChange={event => { const value = event.target.value; setDailyExpense(value);
          setDraft(current => ({...current, extra_daily_spending_fen: Math.round(Number(value) * 100)})); }}/>
      </label><p className="hint">填入未被账本覆盖的日常支出，留空表示不追加。金额只计入假设情景。</p>
      <div className="cashflow-reductions">{Object.entries(labels).filter(([c]) => c !== 'subscription').map(([category, label]) => <label key={category}>{label}减少 {draft.reductions.find(r => r.category === category)?.percent || 0}%<input type="range" aria-label={`${label}减少比例`} min={0} max={100} step={5} value={draft.reductions.find(r => r.category === category)?.percent || 0} onChange={e => updateReduction(category, Number(e.target.value))} /></label>)}</div>
      {subscriptionEvents.length > 0 && <fieldset><legend>在预测中排除订阅扣费</legend>{subscriptionEvents.map(e => <label className="cashflow-check" key={e.reference_id}><input type="checkbox" checked={draft.excluded_subscription_ids.includes(e.reference_id!)} onChange={event => setDraft(s => ({ ...s, excluded_subscription_ids: event.target.checked ? [...s.excluded_subscription_ids, e.reference_id!] : s.excluded_subscription_ids.filter(id => id !== e.reference_id) }))} />{e.label} · 单次 {money(-e.amount_fen)}</label>)}</fieldset>}
      <fieldset><legend>临时收支假设</legend><div className="bill-plan-form"><label>用途<input value={oneOff.label} maxLength={64} onChange={e=>setOneOff({...oneOff,label:e.target.value})}/></label><label>时间（北京时间）<input type="datetime-local" value={oneOff.at} onChange={e=>setOneOff({...oneOff,at:e.target.value})}/></label><label>金额（元）<input type="number" min="0.01" step="0.01" value={oneOff.amount} onChange={e=>setOneOff({...oneOff,amount:e.target.value})}/></label><label>方向<select value={oneOff.direction} onChange={e=>setOneOff({...oneOff,direction:e.target.value})}><option value="expense">支出</option><option value="income">收入</option></select></label><button type="button" disabled={!oneOff.label.trim()||!oneOff.at||Number(oneOff.amount)<=0||!oneOff.amount} onClick={()=>{setDraft(s=>({...s,one_off_events:[...(s.one_off_events||[]),{at:fromBeijingInput(oneOff.at),label:oneOff.label,amount_fen:Math.round(Number(oneOff.amount)*100)*(oneOff.direction==='expense'?-1:1)}]}));setOneOff({label:'',at:'',amount:'',direction:'expense'});}}>添加临时假设</button></div>{draft.one_off_events?.map((event,i)=><p key={i}>{event.label} · {time(event.at)} · {money(event.amount_fen)} <button type="button" className="text-button" onClick={()=>setDraft(s=>({...s,one_off_events:s.one_off_events?.filter((_,k)=>k!==i)}))}>移除此假设</button></p>)}</fieldset>
    </form>
    {error && <p role="alert" className="error">{error} <button type="button" disabled={busy} onClick={retryLatest}>重试</button></p>}{busy && !visibleData && <p role="status">正在读取计划与历史样本…</p>}
    {visibleData && data && <>
      <p>{(busy||error||dirty)&&'上次预测 · '}截止 {time(data.as_of)}，预测至 {time(data.end_exclusive)}（不含终点）；{data.account_id ? '所选储蓄账户' : '全部有效储蓄账户'}。</p>
      <div className="bill-metrics">{[
        ['当前可用现金', money(data.opening_available_fen)],
        [(model?.method === 'insufficient' ? '已知部分期末估计' : '基准期末估计'), money(data.baseline_end_fen)],
        ['情景期末估计', money(data.scenario_end_fen)],
        ['情景期末差额', signedMoney(data.scenario_saving_fen)],
      ].map(([label, value]) => <div key={label}><span>{label}</span><strong>{value}</strong></div>)}</div>
      {model && <section aria-label="消费模型依据"><h4>日常消费估计 · {model.label}</h4>
        <p>历史跨度 {model.history_days} 天，其中 {model.active_days} 天有消费，共 {model.purchase_count} 笔。</p>
        {model.test_periods > 0 && model.model_mae_fen !== null && model.mean_mae_fen !== null
          ? <p>按当前分类和周期设置重算过去 {model.test_periods} 个互不重叠的 {model.horizon_days} 天窗口，累计日常消费的平均绝对误差为 {money(model.model_mae_fen)}，历史日均法为 {money(model.mean_mae_fen)}。回测使用校准前的金额。{model.test_periods < 3 && '可比较的窗口少于 3 个，误差仅供参考。'}</p>
          : <p>可用历史不足以回测 {model.horizon_days} 天累计日常消费的误差。</p>}
      </section>}
      <p className="hint">{data.calibration?.reason} · 消费校准系数 {data.calibration?.factor||1}</p>
      <p>当前占款 {money(data.held_fen)} · 计划流出 {money(data.planned_outflow_fen)} · 历史收入估计 {money(data.estimated_income_fen)} · 周期支出估计 {money(data.estimated_recurring_spending_fen)} · 日常消费估计 {model?.method === 'insufficient' ? '暂无估计' : money(data.estimated_variable_spending_fen)}</p>
      <p className={data.first_negative_date ? 'notice' : 'hint'}>{data.first_negative_date ? `基准路径在 ${data.first_negative_date} 首次低于零，建议核对计划和估计。` : model?.method === 'insufficient' ? '仅按已覆盖的收支推算，日末余额均不低于零。' : '基准预测中的日末余额均不低于零。'}</p>
      {shortfall && <p className="notice" role="status">
        假设情景在 {shortfall.date} 的预计日末可用现金首次低于零，缺口 {money(-shortfall.scenario_balance_fen)}。
      </p>}
      {data.spending_baselines.length === 0 && <p className="hint">近期消费样本不足，基准只覆盖已知计划和可识别的周期收支。可在上方填写每日额外开销。</p>}
      {!!applied?.extra_daily_spending_fen && <p>情景已追加每日 {money(applied.extra_daily_spending_fen)}，本期共 {money(applied.extra_daily_spending_fen * data.days)}。</p>}
      {!hasAssumptions && <p className="hint">当前沿用基准假设。调整减支比例、排除订阅或添加临时收支后，点击“计算情景”可比较余额变化。</p>}
      <CashflowTrendChart series={forecast} opening={data.opening_available_fen} asOf={data.as_of} endExclusive={data.end_exclusive}/>
      <details className="insight-evidence"><summary>计划与估计依据 · {data.events.length} 项</summary>{data.events.map((e, i) => <p key={`${e.reference_id}-${i}`}>{time(e.at)} · {e.label} · {money(e.amount_fen)}{e.excluded_in_scenario && ' · 本次假设排除'}<small>{['salary_estimate', 'recurring_estimate'].includes(e.source) ? `历史周期估计，依据 ${e.evidence_tx_ids.length} 笔流水` : e.source==='scenario'?'本次预测假设':'当前已保存计划，尚未执行'}</small></p>)}{data.spending_baselines.map(b => <p key={b.category}>{labels[b.category]}：{b.sample_count} 笔／{b.observed_months} 个月样本，日均约 {money(b.daily_fen)}；本期基准 {money(b.estimated_total_fen)}，假设 {money(b.scenario_total_fen)}。</p>)}</details>
      <SaveForecast scenario={data.scenario} dirty={!!error||!!dirty} refreshing={busy} onSaved={onSaved}/>
      {data.notices.length > 0 && <ExplanationPopover label="预测方法与数据说明" wide><ul>{data.notices.map(n => <li key={n}>{n}</li>)}</ul></ExplanationPopover>}
    </>}
  </section>;
}
