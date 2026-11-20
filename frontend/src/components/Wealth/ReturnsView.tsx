import {useEffect,useId,useState} from 'react';
import HelpTooltip from '../HelpTooltip';
import WorkspaceTabs from '../WorkspaceTabs';
import type {ReturnsQuery,WealthReturns,WealthPerformance,ReturnScenario,ReturnPeriod} from '../../services/wealthReturns';
import NavPerformanceChart from './NavPerformanceChart';
import './wealthReturns.css';
import {useWealthChoices} from './formOptions';
export interface ReturnsPreviewSource {load:(query:ReturnsQuery,scenario:string)=>Promise<WealthReturns>;scenarios:ReturnScenario[];notice:string;scenarioNotice:(scenario:string)=>string;defaultDate:string;actualBank?:boolean}
interface Props {source:ReturnsPreviewSource;initialProduct?:string;initialPeriod?:ReturnPeriod;initialDate?:string;onClose?:()=>void;onPeriodChange?:(period:ReturnPeriod)=>void}
/** onPeriodChange：聊天收益卡的统计周期存在卡片里，切换时写进卡片，模型读到同一个周期与收益。 */
export default function ReturnsView({source,initialPeriod='day',onClose,onPeriodChange}:Props){
 const periods=useWealthChoices('period').map(choice=>[choice.value as ReturnPeriod,choice.label] as const);
 const [localPeriod,setLocalPeriod]=useState<ReturnPeriod>(initialPeriod),[snapshot,setSnapshot]=useState<{period:ReturnPeriod;data:WealthPerformance}|null>(null),[loading,setLoading]=useState(false),[error,setError]=useState('');
 const tabsId=useId();
 const panelId=tabsId+'-panel';
 const period=onPeriodChange?initialPeriod:localPeriod;
 const setPeriod=onPeriodChange??setLocalPeriod;
 const data=snapshot?.data;
 const previous=!!snapshot&&(!!error||snapshot.period!==period);
 useEffect(()=>{let live=true;setLoading(true);setError('');
  void source.load({scope:'all',period,overview:true},'bank').then(r=>{if(live)setSnapshot(r.performance?{period,data:r.performance}:null);}).catch(()=>{if(live)setError('收益暂时无法读取，请稍后重试。');}).finally(()=>{if(live)setLoading(false);});
  return()=>{live=false;};},[source,period]);
 const signed=(fen:number|null)=>fen===null?'待更新':`${fen>0?'+':fen<0?'-':''}¥${(Math.abs(fen)/100).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})}`;
 return <section className="wealth-returns" aria-label="整体理财表现"><div className="returns-heading"><h2>理财收益</h2><span className="returns-refresh-status" role="status">{loading&&data?'正在更新收益…':''}</span>{onClose&&<button className="secondary" onClick={onClose}>收起收益</button>}</div>
  <WorkspaceTabs id={tabsId} label="收益统计" className="returns-period-tabs" items={periods} value={period} onChange={setPeriod} panelId={()=>panelId} />
  <div role="tabpanel" id={panelId} aria-labelledby={tabsId+'-tab-'+period} tabIndex={0}>
  {loading&&!data&&<p role="status">正在读取收益…</p>}{error&&<p role="alert">{error}</p>}
  {data&&<><p className="returns-note">{previous&&'上次统计 · '}{data.start_date} — {data.end_date} · 全部理财产品，含已清仓收益</p>
   <dl className="returns-summary"><div><dt>{snapshot?.period==='cumulative'?'累计收益':'区间收益'}</dt><dd>{signed(data.amount_fen)}</dd></div><div><dt className="returns-rate-label">收益率<HelpTooltip label="收益率口径说明" text="按期间实际投入、赎回及发生时间校正，非年化收益率。" placement="side" /></dt><dd>{data.rate_percent==null?(data.amount_fen===null?'待更新':'—'):`${Number(data.rate_percent)>0?'+':''}${Number(data.rate_percent).toFixed(2)}%`}</dd></div></dl>
   {data.notice&&<p role="status">{data.notice}</p>}
   <NavPerformanceChart performance={data.points.map(p=>({date:p.date,percent:p.rate_percent===null?null:Number(p.rate_percent)}))}/>
  </>}
  </div>
 </section>;
}
