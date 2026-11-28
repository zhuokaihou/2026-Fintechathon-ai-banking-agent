// Start the Vite development server on the URL in WORKSPACE_TEST_URL.
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const { chromium } = await import(pathToFileURL(process.env.PORTFOLIO_PLAYWRIGHT_MODULE).href);
const browser = await chromium.launch({ executablePath: process.env.PORTFOLIO_BROWSER_EXE });
try {
  const page = await browser.newPage({ reducedMotion: 'reduce' });
  await page.route('**/api/**', route => route.abort());
  await page.goto((process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:3019') + '/tests/taskGraphLinksHarness.html');
  const waiting = page.locator('.nova-task-graph-actions').first();
  await waiting.getByRole('button', { name: '核对订阅日程' }).waitFor();
  assert.equal(await waiting.getByRole('button').count(), 1);
  const card = page.locator('[data-nova-task="calendar:linked"]');
  await card.getByRole('button', { name: '折叠' }).click();
  assert.equal(await card.getByRole('button', { name: '本人确认保存日程' }).isVisible(), false);
  await waiting.getByRole('button', { name: '核对订阅日程' }).press('Enter');
  await card.getByRole('button', { name: '本人确认保存日程' }).waitFor();
  await page.waitForFunction(() => document.activeElement?.getAttribute('data-nova-task') === 'calendar:linked');
  await card.getByRole('button', { name: '本人确认保存日程' }).click();
  await page.getByText('已完成', { exact: true }).first().waitFor();
  const graph = page.locator('.nova-task-graph');
  assert.equal(await graph.getByLabel('需要本人办理的任务卡').count(), 0);
  await graph.getByRole('button', { name: /保存日程/ }).click();
  await graph.getByRole('button', { name: '核对订阅日程' }).click();
  await card.getByRole('button', { name: '本人确认保存日程' }).waitFor();
  console.log('Task graph opens the owned card by keyboard, tracks completion, and preserves a link to completed cards.');
} finally {
  await browser.close();
}
