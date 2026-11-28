import test from 'node:test';
import assert from 'node:assert/strict';
import {cashflowTrend} from '../src/components/BillAnalysis/cashflowTrend.ts';

const start = '2026-11-28T14:35:00+08:00';
const day = 86400_000;
function balances(values: number[]) {
  return values.map((value_fen, i) => ({
    label:new Date(Date.UTC(2026, 10, 28) + i * day).toISOString().slice(0,10),value_fen,
  }));
}

test('两笔订阅产生三条有序且连续变化的趋势，各自保留相同期初和期末', () => {
  const points = balances(Array.from({length:31}, (_,i) => 1992000 - (i>=14 ? 1500 : 0) - (i>=22 ? 2500 : 0)));
  const series = cashflowTrend(points,1992000,start);
  assert.deepEqual([series[0].low,series[0].reference,series[0].high],[1992000,1992000,1992000]);
  assert.deepEqual([series.at(-1)!.low,series.at(-1)!.reference,series.at(-1)!.high],[1988000,1988000,1988000]);
  assert.ok(series.every((p,i)=>p.low<=p.reference && p.reference<=p.high && (!i || p.reference<=series[i-1].reference)));
  assert.ok(series.filter(p=>p.low<p.reference && p.reference<p.high).length>60);
  assert.ok(new Set(series.map(p=>p.reference)).size>60);
  assert.equal(series.at(-1)!.at,Date.parse(start)+30*day);
  assert.equal(points[13].value_fen,1992000);
});

test('混合收入支出与日内预测保留原始金额，旧卡与工作台使用相同期限', () => {
  const points=balances([9900,12000]);
  const end='2026-11-29T14:35:00+08:00';
  const series=cashflowTrend(points,10000,start,end);
  assert.deepEqual(cashflowTrend(points,10000,start),series);
  assert.equal(series.at(-1)!.reference,12000);
  assert.ok(series.some(p=>p.low<p.reference && p.reference<p.high));
  assert.ok(series.every(p=>p.low<=p.reference && p.reference<=p.high));
});

test('零净变化保持水平；午夜的一天与空历史正确显示',()=>{
  const points=balances([5000]);
  const t=cashflowTrend(points,5000,'2026-11-28T00:00:00+08:00');
  assert.equal(t.at(-1)!.at,Date.parse('2026-11-29T00:00:00+08:00'));
  assert.ok(t.every(p=>p.low===5000 && p.high===5000 && p.reference===5000));
  assert.deepEqual(cashflowTrend([],null,start),[]);
});

test('有消费历史时采用历史支出的期末余额；独立假设沿用自己的收支', async () => {
  const {chartTrends} = await import('../src/components/BillAnalysis/cashflowTrend.ts');
  const series = [
    {name:'基准估计',points:balances([4990,4980])},
    {name:'假设情景',points:balances([4990,4980])},
    {name:'历史低支出',points:balances([4995,4990])},
    {name:'历史高支出',points:balances([4985,4970])},
  ];
  const trend=chartTrends(series,5000,start);
  assert.equal(trend.historical,true);
  assert.deepEqual(trend.points.at(-1),{at:Date.parse(start)+day, high:4990,reference:4980,low:4970});
  series[1].points=balances([4990,4580]);
  const custom=chartTrends(series,5000,start);
  assert.equal(custom.historical,false);
  assert.equal(custom.points.at(-1)!.reference,4580);
});
