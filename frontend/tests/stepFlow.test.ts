import test from 'node:test';
import assert from 'node:assert/strict';
import { planningPoolStages, progressNodes, restoreReviewedSteps, shownStep, stepOrder } from '../src/components/Wealth/stepFlow.ts';

const order = stepOrder('recommend');

test('只有从第一步起连续完成的节点算已完成，之后的节点不能跳过去', () => {
  // A restored completion after a gap must stay unavailable.
  const nodes = progressNodes(order, ['match', 'selected']);
  assert.deepEqual(nodes.map(node => node.state), ['done', 'current', 'todo', 'todo', 'todo', 'todo']);
  assert.equal(nodes[1].label, '产品候选');
});

test('规划的三个候选池在进度里共用一个节点，继续后先核对已选产品', () => {
  const planning = stepOrder('planning');
  const candidates = progressNodes(planning, ['match', 'cash_management']);
  assert.deepEqual(candidates.slice(0, 4).map(({label,state})=>[label,state]),
    [['匹配条件','done'],['产品候选','current'],['已选产品','todo'],['规划资金','todo']]);
  const prior = ['match', ...planningPoolStages, 'selected'];
  const restored = restoreReviewedSteps(prior, false);
  assert.equal(shownStep(planning, planning, restored), 'selected');
  assert.equal(shownStep(planning, planning, restoreReviewedSteps(prior, true)), 'budget');
  assert.equal(shownStep(planning, planning, restoreReviewedSteps([...prior, 'budget'], false)), 'allocation');
});

test('一次只显示当前步骤页，全部完成后停在最后一个已完成的页面', () => {
  assert.equal(shownStep(order, ['match', 'candidates', 'selected'], ['match']), 'candidates');
  assert.equal(shownStep(order, ['match', 'candidates', 'selected', 'amounts'], ['match', 'candidates', 'selected']), 'amounts');
  assert.equal(shownStep(order, ['match', 'trade'], ['match', 'candidates', 'selected', 'amounts', 'purchase_review', 'trade']), 'trade');
});
