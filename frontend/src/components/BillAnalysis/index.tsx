import {focusWorkspaceTarget} from '../../utils/workspaceFocus';
import BillChangeReview from './BillChangeReview';
import type {NovaBillAction} from '../../services/nova';
import { useEffect, useMemo, useRef, useState } from 'react';
import ReactECharts from './Chart';
import ExplanationPopover from '../ExplanationPopover';
import * as echarts from 'echarts/core';
import { PieChart, LineChart } from 'echarts/charts';
import { GridComponent, TooltipComponent, AriaComponent, LegendComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { NovaPageContext, BillResultTarget } from '../../services/nova';
import type { Account } from '../../services/bank';
import * as bills from '../../services/bills';
import {ChangeExplanationPanel,SubscriptionInsightsPanel,CashflowPanel} from './Enhancements';
import {BudgetPanel,AnomalyPanel,ForecastHistory,labels,money,errorText} from './Decisions';
import Foundations,{RecurringManagement} from './Foundations';
import Organization from './Organization';
import OverviewCards from './OverviewCards';
import {categoryColor} from './presentation';
import Transactions,{type DetailFilter} from './Transactions';
import {BillTabs,BillPanel,BillDisclosure,sections,submenus,type BillSection,type BillSelection} from './Workspace';
import {accountLabel} from '../../utils/customerLabels';
import './styles.css';
import './workspace.css';

echarts.use([PieChart,LineChart,GridComponent,TooltipComponent,AriaComponent,LegendComponent,CanvasRenderer]);
const currentMonth=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date());
const initialQuery=():bills.BillQuery=>({period:'month',date:currentMonth()});
const dateTime=(value:string)=>new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
const defaultOpen:Record<string,boolean>={anomalies:true,subscriptions:false,recurring:true,cashflow:false,history:false,merchants:true,rules:false};

type Props={navigation?:{id:string;target:BillResultTarget;action?:NovaBillAction};accounts:Account[];revision:number;onViewCashflows?:()=>void;onContextChange?:(context:NovaPageContext)=>void;onManageSubscription?:(id:string)=>void};
export default function BillAnalysis({navigation,accounts,revision,onViewCashflows,onContextChange,onManageSubscription}:Props) {
 const [section,setSection]=useState<BillSection>('overview');
 const [expanded,setExpanded]=useState(defaultOpen),[focused,setFocused]=useState<Record<string,string>>({checks:'anomalies',forecast:'recurring',organize:'merchants'});
 const [selections,setSelections]=useState<Record<string,BillSelection|null>>({});
 const [selectionLabels,setSelectionLabels]=useState<Record<string,string>>({});
 const [metadataRevision,setMetadataRevision]=useState(0),[forecastRevision,setForecastRevision]=useState(0);
 const [draft,setDraft]=useState(initialQuery),[result,setResult]=useState<bills.BillAnalysis|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const [catalog,setCatalog]=useState<bills.FoundationCatalog|null>(null),[catalogError,setCatalogError]=useState(''),[catalogRetry,setCatalogRetry]=useState(0);
 const [detailFilter,setDetailFilter]=useState<DetailFilter>({label:'报告内已完成明细'}),[page,setPage]=useState(1);
 const [budgetMonth,setBudgetMonth]=useState(currentMonth),[budgetMonthDraft,setBudgetMonthDraft]=useState(currentMonth);
 const [forecastAccount,setForecastAccount]=useState<string|null>(null);
 const applied=useRef(initialQuery()),sequence=useRef(0);
 const changed=()=>setMetadataRevision(n=>n+1);
 const selectAt=(key:string,item:BillSelection|null,label='')=>{setSelections(items=>({...items,[key]:item}));setSelectionLabels(items=>({...items,[key]:label}));};
 const load=async(query:bills.BillQuery,applyDraft=false)=>{
   const id=++sequence.current;setBusy(true);setError('');
   try{const data=await bills.analysis(query);if(id!==sequence.current)return;
     if(JSON.stringify(applied.current)!==JSON.stringify(data.query)){setPage(1);setDetailFilter({label:data.query.category?`${labels[data.query.category]}消费`:'报告内已完成明细'});setSelections(items=>({...items,overview:null,transactions:null,anomalies:null,subscriptions:null}));}
     applied.current=data.query;setResult(data);if(applyDraft)setDraft(data.query);
   }catch(e){if(id===sequence.current)setError(errorText(e));}finally{if(id===sequence.current)setBusy(false);}
 };
 useEffect(()=>{void load(applied.current);return()=>{sequence.current++;};},[revision,metadataRevision]);
 useEffect(()=>{let live=true;setCatalogError('');bills.foundations().then(data=>{if(live)setCatalog(data);}).catch(e=>{if(live)setCatalogError(errorText(e));});return()=>{live=false;};},[revision,metadataRevision,catalogRetry]);
 const submenu=section in submenus?submenus[section as keyof typeof submenus]:null;
 const subsection=submenu?.find(([id])=>id===focused[section]&&expanded[id])?.[0]||submenu?.find(([id])=>expanded[id])?.[0];
 const featureKey=subsection||section;
 const selected=selections[featureKey]||null;
 const historical=['overview','transactions','checks'].includes(section);
 const pageContext=useMemo<NovaPageContext>(()=>({version:1,page:'insights',
   ...(historical&&result?{filters:result.query,observed_as_of:result.as_of,details:{category:detailFilter.category,tx_ids:detailFilter.tx_ids?.split(',').slice(0,10)||[],page}}:{}),
   ...(selected?.type==='transaction'?{selected:{type:'transaction',id:selected.id}}:{}),
   bill_workspace:{section,...(subsection?{subsection}:{}),...(section==='budgets'?{budget_month:budgetMonth}:{}),...(subsection==='cashflow'?{account_id:forecastAccount}:{}),...(selected?{selected}:{} )},
 }),[section,subsection,historical,result,detailFilter,page,selected,budgetMonth,forecastAccount]);
 useEffect(()=>{onContextChange?.(pageContext);},[pageContext,onContextChange]);
 const drill=(category?:string,tx_ids?:string,label='报告内已完成明细')=>{setDetailFilter({category,tx_ids,label});setPage(1);selectAt('transactions',null);setSection('transactions');setNavigationFocus('bill-panel-transactions');};
 // A result-card link deliberately opens current bank data, never rewrites the snapshot.
 const handledNavigation=useRef<string>();
 const [navigationFocus, setNavigationFocus] = useState<string>();
 const [manualReview,setManualReview]=useState<{card:NovaBillAction;section:BillSection}>();
 useEffect(()=>{
   if(!navigation||handledNavigation.current===navigation.id)return;
   let live=true;
   const apply=async()=>{
     const dest=navigation.target;
     setSection(dest.section);
     if(navigation.action)setManualReview({card:navigation.action,section:dest.section});
     if(dest.subsection){setExpanded(items=>({...items,[dest.subsection!]:true}));setFocused(items=>({...items,[dest.section]:dest.subsection!}));}
     if(dest.budget_month){setBudgetMonth(dest.budget_month);setBudgetMonthDraft(dest.budget_month);}
     if(dest.subsection==='cashflow')setForecastAccount(dest.account_id??null);
     if(dest.query){await load(dest.query,true);if(!live)return;}
     if(dest.section==='transactions'){
       const ids = dest.tx_id ? [dest.tx_id] : dest.tx_ids;
       setPage(1);
       setDetailFilter({tx_ids:ids?.length?ids.join(','):undefined,label:ids?.length?'关联流水 · 最新查询':'查询范围内明细 · 最新查询'});
       selectAt('transactions',dest.tx_id&&!navigation.action?{type:'transaction',id:dest.tx_id}:null);
     }
     handledNavigation.current=navigation.id;
     if(navigation.action)setNavigationFocus('bill-manual-review');
     else if(!dest.tx_id)setNavigationFocus(dest.subsection ? 'bill-feature-' + dest.subsection : 'bill-panel-' + dest.section);
   };
   void apply();return()=>{live=false;};
 },[navigation]);
 useEffect(() => {
   if (!navigationFocus) return;
   if(focusWorkspaceTarget(navigationFocus))setNavigationFocus(undefined);
 }, [navigationFocus, result, section]);
 const selectTransaction=(key:string,id:string)=>selectAt(key,{type:'transaction',id},'已选中一笔流水');
 const toggle=(id:string,open:boolean)=>{setExpanded(items=>({...items,[id]:open}));if(open)setFocused(items=>({...items,[section]:id}));};
 const focus=(group:string,id:string)=>setFocused(items=>items[group]===id?items:{...items,[group]:id});
 const openBudget = (month: string, item?: bills.BudgetItem) => {
   setBudgetMonth(month);
   setBudgetMonthDraft(month);
   selectAt('budgets', item ? {type:'budget', id:item.budget_id} : null,
     item ? `${month} · ${item.category ? labels[item.category] : '总预算'}` : '');
   setSection('budgets');
   setNavigationFocus('bill-panel-budgets');
 };
 const openAnomaly = (item?: bills.Anomaly) => {
   setExpanded(items => ({...items, anomalies:true}));
   setFocused(items => ({...items, checks:'anomalies'}));
   selectAt('anomalies', item ? {type:'anomaly', id:item.anomaly_id} : null, item?.title);
   setSection('checks');
   setNavigationFocus(item ? `bill-anomaly-${item.anomaly_id}` : 'bill-feature-anomalies');
 };
 const transactionSelection=selections.transactions;
 const subscriptionSelection=selections.subscriptions;
 const reportContent=result?<>
      <OverviewCards result={result} revision={revision+metadataRevision}
        onTransactions={() => drill()} onBudget={openBudget} onAnomaly={openAnomaly} />
      <div className="bill-submetrics">
        <span>报告流入 {money(result.totals.inflow_fen)}</span><span>报告流出 {money(result.totals.outflow_fen)}</span>
        <span>报告净流入 {money(result.totals.net_inflow_fen)}</span><span>已完成 {result.totals.count} 笔</span>
      </div>
      <details className="bill-overview-details"><summary>查看退款、转账和对比区间</summary>
        <p>已关联退款 {money(result.totals.linked_refund_fen)} · 未关联退款 {money(result.totals.unlinked_refund_fen)}</p>
        <p>转入 {money(result.totals.transfer_in_fen)} · 转出 {money(result.totals.transfer_out_fen)}</p>
        <p>对比范围 {dateTime(result.previous_start)} 至 {dateTime(result.previous_end_exclusive)}（不含终点）</p>
      </details>
      {result.totals.count === 0 && <p className="bill-empty">这个范围内暂无纳入报告的已完成交易。可以切换月份或账户查看。</p>}
      <div className="bill-charts"><div><h3>消费去向</h3>{result.totals.consumption_fen ? <ReactECharts echarts={echarts} style={{ height: 250 }} option={{ aria: { enabled: true, description: `消费分类：${result.categories.map(c => `${c.label}${money(c.amount_fen)}`).join('，')}。点击分类可查看流水。` }, tooltip: { trigger: 'item', valueFormatter: (v: number) => money(v) }, series: [{ type: 'pie', radius: ['43%', '68%'], label: { formatter: '{b}\n{d}%' }, data: result.categories.filter(c => c.amount_fen > 0).map(c => ({ name: c.label, value: c.amount_fen, category: c.category, itemStyle: {color: categoryColor(c.category)} })) }] }} onEvents={{ click: (params: { data: { category: string }; name: string }) => drill(params.data.category, undefined, `${params.name}消费`) }} /> : <p className="bill-empty">暂无消费数据</p>}</div>
        <div><h3>{result.query.period === 'month' ? '每日' : '每月'}消费趋势</h3><ReactECharts echarts={echarts} style={{ height: 250 }} option={{ aria: { enabled: true, description: `消费趋势，金额单位人民币元：${result.trend.map(p => `${p.date} ${money(p.consumption_fen)}`).join('，')}` }, tooltip: { trigger: 'axis', valueFormatter: (v: number) => money(v) }, grid: { left: 65, right: 15, bottom: 35, top: 25 }, xAxis: { type: 'category', data: result.trend.map(p => p.date.slice(5)) }, yAxis: { type: 'value', axisLabel: { formatter: (v: number) => `¥${v / 100}` } }, series: [{ name: '消费原额', type: 'line', data: result.trend.map(p => p.consumption_fen), itemStyle: { color: '#ad490d' }, areaStyle: { color: '#fff0df' }, showSymbol: result.trend.length < 15 }] }} /></div></div>
      <div className="bill-category-list">{result.categories.map(c => <button className="secondary" key={c.category} onClick={() => drill(c.category, undefined, `${c.label}消费`)}><i aria-hidden="true" style={{backgroundColor:categoryColor(c.category)}} />{c.label} · {money(c.amount_fen)} · {c.share_percent}% · {c.count} 笔 · 关联退款 {money(c.refund_fen)} · 净额 {money(c.net_amount_fen)}</button>)}</div>
      <ChangeExplanationPanel key={JSON.stringify(result.query)} result={result}
        onCategory={category => drill(category, undefined, `${labels[category]}消费`)}
        onTransaction={(category, txId) => {
          drill(category, txId, '本期变化关联流水');
          selectTransaction('transactions', txId);
        }} />
      <div className="bill-report"><h3>账单总结</h3>{result.report.map(line => <p key={line}>{line}</p>)}</div>
      {section === 'overview' && <ExplanationPopover label="统计口径与数据说明" wide>
        <ul>{result.notices.map((line, index) => <li key={index}>{line}</li>)}</ul>
        <p>统计截至 {dateTime(result.as_of)}。补录交易后，原账期的统计可能更新。</p>
      </ExplanationPopover>}
 </>:<p className="bill-empty">正在准备账单报告。</p>;
 return <section className="bills bill-workspace" aria-label="账单工作台">

  <div className="bill-task-bar workspace-tab-bar">
    <BillTabs items={sections} value={section} onChange={value=>setSection(value as BillSection)} label="账单功能导航" prefix="bill"/>
  </div>
  {selected&&<div className="bill-selection" role="status"><span>{selectionLabels[featureKey]||'已选择当前对象'} · 已同步给 NOVA</span><button type="button" className="text-button" onClick={()=>selectAt(featureKey,null)}>清除选择</button></div>}
  <div hidden={!historical} className="bill-report-scope">
    <details className="bill-scope-filter"><summary>调整账单筛选 · {result?.query.date||applied.current.date} · {result?.query.account_id?accountLabel(result.query.account_id,accounts):'全部账户'}</summary>
    <form className="bill-filters" onSubmit={e => { e.preventDefault(); void load(draft, true); }}>
      <label>报告类型<select value={draft.period} onChange={e => { const period = e.target.value as 'month' | 'year'; setDraft({ ...draft, period, date: period === 'year' ? draft.date.slice(0, 4) : `${draft.date.slice(0, 4)}-${currentMonth().slice(5)}` }); }}><option value="month">月度账单</option><option value="year">年度账单</option></select></label>
      <label>{draft.period === 'month' ? '月份' : '年份'}<input aria-label="账单时间" required type={draft.period === 'month' ? 'month' : 'number'} min={draft.period === 'month' ? '2000-01' : '2000'} max={draft.period === 'month' ? currentMonth() : currentMonth().slice(0, 4)} value={draft.date} onChange={e => setDraft({ ...draft, date: e.target.value })} /></label>
      <label>账户<select value={draft.account_id || ''} onChange={e => setDraft({ ...draft, account_id: e.target.value || null })}><option value="">全部账户</option>{accounts.map(a => <option key={a.account_id} value={a.account_id}>{a.card_number}</option>)}</select></label>
      <label>消费分类<select value={draft.category || ''} onChange={e => setDraft({ ...draft, category: e.target.value || null })}><option value="">全部分类及收支</option>{Object.entries(labels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label>用户标签<select aria-label="用户标签" value={draft.tag_id || ''} onChange={e => setDraft({ ...draft, tag_id: e.target.value || null })}><option value="">全部标签</option>{catalog?.tags.map(t => <option key={t.tag_id} value={t.tag_id}>{t.name} · {t.transaction_count} 笔</option>)}</select></label>
      <button disabled={busy}>{busy ? '正在分析…' : '查看账单'}</button>
    </form>

    </details>
    <div className="bill-scope-caption">
      <span>{result&&`报告范围：${result.query.date} · ${result.partial?'本期尚未结束，比较上期同期':'完整账期'} · 截止 ${dateTime(result.as_of)}`}</span>
      <span className="bill-refresh-status" role="status">{busy?'正在更新账单…':''}</span>
    </div>
    {error&&<p className="error" role="alert">{error} <button onClick={()=>void load(applied.current)}>重新加载</button></p>}
  </div>
  {manualReview?.section===section&&<section id="bill-manual-review" className="card bill-manual-review" aria-label="账单修改核对" tabIndex={-1}>
    <BillChangeReview card={manualReview.card} disabled={false} onActivity={changed}
      onUpdated={card=>setManualReview(current=>current?.card.action_id===card.action_id?{...current,card}:current)}/>
  </section>}
  <BillPanel active={section==='overview'} id="bill-panel-overview" labelledBy="bill-tab-overview"><div className="card bill-block" data-bill-feature="overview">{reportContent}<p className="hint">{onViewCashflows&&<button type="button" className="text-button" onClick={onViewCashflows}>查看含理财申赎的资金流水</button>}</p></div></BillPanel>
  <BillPanel active={section==='transactions'} id="bill-panel-transactions" labelledBy="bill-tab-transactions"><div className="card bill-block" data-bill-feature="transactions">{result&&<Transactions result={result} accounts={accounts} filter={detailFilter} page={page} onPage={value=>{setPage(value);selectAt('transactions',null);}} selected={transactionSelection?.type==='transaction'?transactionSelection.id:null} onSelect={id=>selectTransaction('transactions',id)} onReset={()=>drill()} revision={revision+metadataRevision} onSaved={changed}/>}</div></BillPanel>
  <BillPanel active={section==='budgets'} id="bill-panel-budgets" labelledBy="bill-tab-budgets"><div className="card bill-block" data-bill-feature="budgets"><form className="bill-inline-scope" onSubmit={event=>{event.preventDefault();setBudgetMonth(budgetMonthDraft);selectAt('budgets',null);}}><label>预算月份<input type="month" required min="2000-01" max="2099-12" value={budgetMonthDraft} onChange={e=>setBudgetMonthDraft(e.target.value)}/></label><button>查看本月预算</button></form><p className="hint">当前预算月份：{budgetMonth}。预算独立于历史报告的分类和标签筛选。</p><BudgetPanel month={budgetMonth} accounts={accounts} revision={revision+metadataRevision} onChanged={changed} onSelect={item=>selectAt('budgets',item?{type:'budget',id:item.budget_id}:null,item?`${item.month} · ${item.category?labels[item.category]:'总预算'}`:'')}/></div></BillPanel>
  <BillPanel active={section==='checks'} id="bill-panel-checks" labelledBy="bill-tab-checks">
   <BillDisclosure id="anomalies" title="异常核对" description="查看提示与依据，记录核对状态和备注。" open={expanded.anomalies} onToggle={open=>toggle('anomalies',open)} onFocus={()=>focus('checks','anomalies')}>{result&&<AnomalyPanel result={result} onChanged={changed} onDrill={item=>drill(item.category||undefined,item.tx_ids.join(',')||undefined,item.title)} selectedId={selections.anomalies?.id} onSelect={item=>selectAt('anomalies',item?{type:'anomaly',id:item.anomaly_id}:null,item?.title)}/>}</BillDisclosure>
   <BillDisclosure id="subscriptions" title="订阅扣费核对" description="区分已发生扣费与订阅计划，核对涨价和重复扣费。" open={expanded.subscriptions} onToggle={open=>toggle('subscriptions',open)} onFocus={()=>focus('checks','subscriptions')}>{result&&<SubscriptionInsightsPanel result={result} accounts={accounts} revision={revision+metadataRevision} onManage={onManageSubscription}
     selected={subscriptionSelection?.type==='transaction'?subscriptionSelection.id:undefined}
     onSelect={id=>id?selectTransaction('subscriptions',id):selectAt('subscriptions',null)} onSaved={changed}/>}</BillDisclosure>
  </BillPanel>
  <BillPanel active={section==='forecast'} id="bill-panel-forecast" labelledBy="bill-tab-forecast">
   <BillDisclosure id="recurring" title="周期收支" description="建立或编辑固定收支，选择纳入预测的记录。" open={expanded.recurring} onToggle={open=>toggle('recurring',open)} onFocus={()=>focus('forecast','recurring')}><RecurringManagement accounts={accounts} revision={revision+metadataRevision} onChanged={changed} onManage={onManageSubscription} onSelect={id=>selectAt('recurring',id?{type:'recurring',id}:null,id?'已选择一项周期收支':'')}/></BillDisclosure>
   <BillDisclosure id="cashflow" title="现金流预测" description="从现实现在起算，调整减支或临时收支假设。" open={expanded.cashflow} onToggle={open=>toggle('cashflow',open)} onFocus={()=>focus('forecast','cashflow')}><label>预测账户<select aria-label="预测账户" value={forecastAccount||''} onChange={event=>setForecastAccount(event.target.value||null)}><option value="">全部有效储蓄账户</option>{accounts.filter(a=>a.account_type==='savings').map(a=><option key={a.account_id} value={a.account_id}>{accountLabel(a.account_id,accounts)}</option>)}</select></label><CashflowPanel accountId={forecastAccount} revision={revision+metadataRevision} onSaved={()=>setForecastRevision(n=>n+1)}/></BillDisclosure>
   <BillDisclosure id="history" title="预测复盘" description="查看保存的基准，按原预测区间与实际收支比较。" open={expanded.history} onToggle={open=>toggle('history',open)} onFocus={()=>focus('forecast','history')}><ForecastHistory revision={revision+metadataRevision+forecastRevision}/></BillDisclosure>
  </BillPanel>
  <BillPanel active={section==='organize'} id="bill-panel-organize" labelledBy="bill-tab-organize">
   {catalogError&&<p role="alert" className="error">{catalogError} <button onClick={()=>setCatalogRetry(n=>n+1)}>重新加载目录</button></p>}
   <BillDisclosure id="merchants" title="商户管理" description="管理别名、归并与拆分，查看历史变更。" open={expanded.merchants} onToggle={open=>toggle('merchants',open)} onFocus={()=>focus('organize','merchants')}><Foundations revision={revision+metadataRevision} onChanged={changed} onSelect={id=>selectAt('merchants',id?{type:'merchant',id}:null,id?catalog?.merchants.find(m=>m.merchant_id===id)?.name||'已选择商户':'')}/></BillDisclosure>
   <BillDisclosure id="rules" title="分类与标签" description="查看分类规则及标签目录，定位关联流水。" open={expanded.rules} onToggle={open=>toggle('rules',open)} onFocus={()=>focus('organize','rules')}><Organization catalog={catalog} revision={revision+metadataRevision} onChanged={changed} onSelect={item=>selectAt('rules',item)} onTag={id=>{void load({...applied.current,tag_id:id},true);drill();}}/></BillDisclosure>
  </BillPanel>
 </section>;
}
