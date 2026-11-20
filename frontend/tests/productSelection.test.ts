import test from 'node:test';
import assert from 'node:assert/strict';
import { emptyProductSelection, selectRefs } from '../src/components/Wealth/productSelection.ts';

const share = (product_id: string, share_class: 'A' | 'C') => ({ product_id, product_version: 1, share_class, tradable: true,
  status: 'on_sale', product_risk_level: 2 });
const fund = { family_id: 'FAM-1', name: '测试债基', bucket: 'stable', share_classes: [share('F01A', 'A'), share('F01C', 'C')] } as never;

test('同一只基金重复指定份额时以最后一次为准，不会因切换而取消勾选', () => {
  const state = selectRefs(emptyProductSelection('ctx'), [fund], [
    { product_id: 'F01A', product_version: 1 }, { product_id: 'F01C', product_version: 1 }]);
  assert.equal(state.items.length, 1);
  assert.equal(state.items[0].share.product_id, 'F01C');
  assert.equal(state.preferredShares['FAM-1'], 'F01C');
});
