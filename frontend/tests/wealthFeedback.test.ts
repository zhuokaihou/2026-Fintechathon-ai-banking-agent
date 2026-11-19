import test from 'node:test';
import assert from 'node:assert/strict';
import { wealthFeedback } from '../src/utils/wealthFeedback.ts';

test('规划期间净值刚更新时提示再点一次继续，不再笼统地说授权已变化', () => {
  const text = wealthFeedback('PORTFOLIO_FACTS_STALE');
  assert.match(text, /再操作一次/);
  assert.doesNotMatch(text, /授权已变化/);
});

test('候选列表过期与方案版本变化各有对应提示', () => {
  assert.match(wealthFeedback('PORTFOLIO_CANDIDATE_SELECTION_STALE'), /候选产品列表已经更新/);
  assert.match(wealthFeedback('PORTFOLIO_SNAPSHOT_STALE'), /整体方案已经更新/);
  assert.match(wealthFeedback('STALE_PLAN'), /授权已变化/);
});
