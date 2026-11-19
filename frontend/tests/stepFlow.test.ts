import test from 'node:test';
import assert from 'node:assert/strict';
import { progressNodes, shownStep, stepOrder } from '../src/components/Wealth/stepFlow.ts';

const order = stepOrder('recommend');

test('只有从第一步起连续完成的节点算已完成，之后的节点不能跳过去', () => {
  // “已选产品”在勾选时自动完成，但“产品候选”还没点继续，因此它不能算已完成。
  const nodes = progressNodes(order, ['match', 'selected']);
  assert.deepEqual(nodes.map(node => node.state), ['done', 'current', 'todo', 'todo', 'todo', 'todo']);
  assert.equal(nodes[1].label, '产品候选');
});

test('一次只显示当前步骤页，全部完成后停在最后一个已完成的页面', () => {
  assert.equal(shownStep(order, ['match', 'candidates', 'selected'], ['match']), 'candidates');
  assert.equal(shownStep(order, ['match', 'candidates', 'selected', 'amounts'], ['match', 'candidates', 'selected']), 'amounts');
  assert.equal(shownStep(order, ['match', 'trade'], ['match', 'candidates', 'selected', 'amounts', 'purchase_review', 'trade']), 'trade');
});
