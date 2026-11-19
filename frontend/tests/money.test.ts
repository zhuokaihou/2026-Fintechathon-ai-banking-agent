import test from 'node:test';
import assert from 'node:assert/strict';
import { fenToYuanText, formatFen, formatYuan, formatYuanText, maskCard, yuanTextToFen } from '../src/utils/money.ts';

test('金额统一千分位、两位小数', () => {
  assert.equal(formatFen(5_000_000), '¥50,000.00');
  assert.equal(formatFen(5), '¥0.05');
  assert.equal(formatFen(-12_000), '−¥120.00');
  assert.equal(formatYuan(7219.12), '¥7,219.12');
  assert.equal(formatYuan(0.1 + 0.2), '¥0.30');
  assert.equal(formatYuan(1999.995 / 100 * 100), '¥2,000.00');
});

test('未知金额不显示成 0', () => {
  assert.equal(formatFen(null), '—');
  assert.equal(formatYuan(undefined), '—');
  assert.equal(formatYuan(Number.NaN), '—');
});

test('用户填写的金额文本', () => {
  assert.equal(formatYuanText('1200.5'), '¥1,200.50');
  assert.equal(formatYuanText('300'), '¥300.00');
  assert.equal(formatYuanText('待定'), '¥待定');
});

test('卡号分组显示', () => {
  assert.equal(maskCard('6222****8842'), '6222 **** 8842');
  assert.equal(maskCard('6222000011118842'), '6222 **** 8842');
  assert.equal(maskCard(null), '—');
});

test('任务卡金额在元文本和整数分之间互转，不经过浮点误差', () => {
  assert.equal(yuanTextToFen('100'), 10000);
  assert.equal(yuanTextToFen('0.1'), 10);
  assert.equal(yuanTextToFen(' 123.45 '), 12345);
  assert.equal(yuanTextToFen('19.99'), 1999);
  assert.equal(yuanTextToFen('0'), null);
  assert.equal(yuanTextToFen('1.234'), null);
  assert.equal(yuanTextToFen('-5'), null);
  assert.equal(yuanTextToFen('一百'), null);
  assert.equal(fenToYuanText(10000), '100');
  assert.equal(fenToYuanText(12340), '123.4');
  assert.equal(fenToYuanText(5), '0.05');
  assert.equal(fenToYuanText(null), '');
});
