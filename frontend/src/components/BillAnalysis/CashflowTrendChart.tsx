import {useMemo} from 'react';
import * as echarts from 'echarts/core';
import {LineChart} from 'echarts/charts';
import {AriaComponent, GridComponent, LegendComponent, TooltipComponent} from 'echarts/components';
import {CanvasRenderer} from 'echarts/renderers';
import type {BillResultChart} from '../../services/nova';
import {NovaResultTable} from '../NovaResultTable';
import Chart from './Chart';
import {chartTrends} from './cashflowTrend';
import {money} from './presentation';

echarts.use([LineChart, GridComponent, TooltipComponent, LegendComponent, AriaComponent, CanvasRenderer]);

const seriesStyles = [
  {key:'high', name:'宽松', color:'#257b75', type:'dashed'},
  {key:'reference', name:'参考', color:'#6556ab', type:'solid'},
  {key:'low', name:'偏紧', color:'#ad612d', type:'dotted'},
] as const;
const dateLabel = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', month:'2-digit', day:'2-digit'});

export default function CashflowTrendChart({series, opening, asOf, endExclusive}: {
  series: BillResultChart['series']; opening: number | null; asOf: string; endExclusive?: string;
}) {
  const {points, path, historical} = useMemo(() => chartTrends(series, opening, asOf, endExclusive),
    [series, opening, asOf, endExclusive]);
  const varies = points.some(p => p.high !== p.low);
  const option: echarts.EChartsCoreOption = {
    animation:false, aria:{enabled:true,description:historical ? '按历史低支出、参考及高支出比较未来可用现金趋势。' : '按收支节奏比较宽松、参考和偏紧情景。'},
    tooltip:{trigger:'axis', renderMode:'richText', confine:true, valueFormatter:(v:number)=>money(v)},
    legend:{bottom:0, textStyle:{fontSize:12,color:'#574c6c'}},
    grid:{left:8,right:18,top:20,bottom:43,containLabel:true},
    xAxis:{type:'time', min:points[0]?.at, max:points[points.length-1]?.at,
      splitNumber:5, axisLabel:{hideOverlap:true,formatter:(at:number)=>dateLabel.format(at)},
      axisPointer:{label:{formatter:({value}:{value:number})=>dateLabel.format(value)}}},
    yAxis:{type:'value',scale:true,minInterval:1,axisLabel:{formatter:(v:number)=>money(v)}},
    series:seriesStyles.filter(s=>varies || s.key==='reference').map(s=>({
      name:historical ? {high:'低支出',reference:'参考',low:'高支出'}[s.key] : s.name,type:'line', smooth:0.25,smoothMonotone:'x',showSymbol:false,
      itemStyle:{color:s.color},lineStyle:{width:s.key==='reference'?3:2.5,type:s.type},
      encode:{x:0,y:1,tooltip:[1]},data:points.map(p=>[p.at,p[s.key]]),
    })),
  };
  return <section className="bill-result-chart cashflow-chart" aria-label="未来可用现金趋势">
    <h4>未来可用现金 · 情景趋势</h4>
    <p className="hint">{historical
      ? '低、高支出取自历史完整周的最低、最高日均消费，参考线采用本次基准预测。曲线展示平滑趋势，计划扣款和日末余额按原日期列在下表。'
      : varies
      ? '三种情景沿用相同的收支金额。支出偏早、收入偏晚时现金偏紧，反之较宽松。曲线展示平滑趋势，具体日期和余额见下表。'
      : points.length ? '这段时间的预计净余额持平，三种收支节奏得到相同的趋势。' : '本次范围内暂无可绘制的趋势数据。'}</p>
    {points.length > 0 && <Chart option={option} style={{height:280}}/>}
    <details><summary>查看逐日预计余额</summary>
      <NovaResultTable label="逐日预计余额" className="bill-result-table"><thead><tr><th scope="col">日期</th>
        {series.map(line=><th key={line.name} scope="col" data-column="number">{line.name}</th>)}</tr></thead>
        <tbody>{path.map((point,i)=><tr key={point.label}><th scope="row">{point.label}</th>
          {series.map(line=><td key={line.name} data-column="number">{line.points[i]?.label === point.label ? money(line.points[i].value_fen) : '—'}</td>)}</tr>)}</tbody>
      </NovaResultTable>
    </details>
  </section>;
}
