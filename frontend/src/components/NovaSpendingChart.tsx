import {useMemo, useState} from 'react';
import * as echarts from 'echarts/core';
import {PieChart} from 'echarts/charts';
import {TooltipComponent} from 'echarts/components';
import {CanvasRenderer} from 'echarts/renderers';
import Chart from './BillAnalysis/Chart';
import {categoryColor, money} from './BillAnalysis/presentation';
import type {BillResultChart, BillResultTarget} from '../services/nova';

echarts.use([PieChart, TooltipComponent, CanvasRenderer]);

type Points = BillResultChart['series'][number]['points'];
const percent = new Intl.NumberFormat('zh-CN', {style: 'percent', maximumFractionDigits: 1});
const shareText = (share: number) => share > 0 && share < 0.0005 ? '<0.1%' : percent.format(share);

export default function NovaSpendingChart({points, onNavigate}: {
  points: Points;
  onNavigate: (target: BillResultTarget) => void;
}) {
  const [view, setView] = useState<'donut' | 'bar'>('donut');
  const total = points.reduce((sum, point) => sum + point.value_fen, 0);
  const categories = useMemo(() => [...points].sort((a, b) => b.value_fen - a.value_fen).map(point => ({
    ...point,
    color: categoryColor(point.target?.query?.category, point.label),
    share: total ? point.value_fen / total : 0,
  })), [points, total]);
  const largest = categories[0];
  const donutOption = useMemo<echarts.EChartsCoreOption>(() => ({
    animation: false,
    tooltip: {
      trigger: 'item', renderMode: 'richText', confine: true,
      formatter: ({dataIndex}: {dataIndex: number}) => {
        const entry = categories[dataIndex];
        return entry.label + '  ' + shareText(entry.share) + '\n' + money(entry.value_fen);
      },
    },
    series: [{
      type: 'pie', radius: ['68%', '91%'], label: {show: false},
      data: categories.map(point => ({
        name: point.label, value: point.value_fen, itemStyle: {color: point.color},
      })),
    }],
  }), [categories]);

  return <section className="bill-result-chart nova-spending" aria-label="消费分类占比">
    <div className="nova-spending-heading">
      <div><h4>消费分类占比</h4><small>消费原额合计 {money(total)}</small></div>
      {total > 0 && <div className="nova-spending-switch" role="group" aria-label="选择图表">
        <button type="button" aria-pressed={view === 'donut'} onClick={() => setView('donut')}>圆环图</button>
        <button type="button" aria-pressed={view === 'bar'} onClick={() => setView('bar')}>柱状图</button>
      </div>}
    </div>
    {total === 0 ? <p className="bill-result-empty">本期暂无消费原额可计算占比</p> :
      <div className={'nova-spending-body ' + (view === 'donut' ? 'with-donut' : 'with-bars')}>
        {view === 'donut' && <div className="nova-spending-ring">
          <Chart option={donutOption} style={{height: '100%'}} onEvents={{click: event => {
            const target = categories[event.dataIndex]?.target;
            if (target) onNavigate(target);
          }}}/>
          <div className="nova-spending-center" aria-hidden="true">
            <strong>{shareText(largest.share)}</strong><span>{largest.label}占比</span>
          </div>
        </div>}
        <ul className="nova-spending-list">
          {categories.map(point => {
            const {target} = point;
            return <li key={target?.query?.category ?? point.label}>
              <div className="nova-spending-row">
                <span className="nova-spending-dot" aria-hidden="true" style={{background: point.color}}/>
                {target ? <button type="button" onClick={() => onNavigate(target)}
                  aria-label={'查看' + point.label + '消费明细'}>{point.label}</button> : <span>{point.label}</span>}
                <span className="nova-spending-amount">{money(point.value_fen)}</span>
                <strong>{shareText(point.share)}</strong>
              </div>
              {view === 'bar' && <div className="nova-spending-track" aria-hidden="true">
                <div style={{width: (point.share * 100) + '%', background: point.color}}/>
              </div>}
            </li>;
          })}
        </ul>
      </div>}
  </section>;
}
