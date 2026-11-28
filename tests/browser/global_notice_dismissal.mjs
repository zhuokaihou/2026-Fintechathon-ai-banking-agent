// All APIs are intercepted. No banking or model requests leave the browser.
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const { chromium } = await import(pathToFileURL(process.env.PORTFOLIO_PLAYWRIGHT_MODULE).href);
const browser = await chromium.launch({ executablePath: process.env.PORTFOLIO_BROWSER_EXE, headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const errors = [];
let securityReads = 0;
let finished = false;
let generation = 1;
page.on('pageerror', error => errors.push(String(error)));

await page.addInitScript(() => {
  localStorage.setItem('token', 'isolated-placeholder');
  localStorage.setItem('bank-user', JSON.stringify({ user_id: 'NOTICE', name: '隔离验证' }));
  localStorage.setItem('scheduled-task-NOTICE', 'notice-task');
});

await page.route('**/api/**', route => {
  const path = new URL(route.request().url()).pathname;
  const json = body => route.fulfill({ json: body });
  if (path.endsWith('/security/status')) {
    securityReads++;
    return json({ trade_locked: true, message: '隔离安全状态', locks: [{
      scope: 'trade', reason_code: 'TOTP_INVALID', generation,
      locked_until: '2099-12-31T12:00:00Z', retry_after: 180 - securityReads,
    }] });
  }
  if (path.endsWith('/tasks/notice-task')) {
    return json({
      task_id: 'notice-task', phase: finished ? 'FINISHED' : 'WAITING_EXECUTION',
      outcome: finished ? 'CANCELLED' : null, state_version: finished ? 2 : 1,
      allowed_actions: finished ? [] : ['cancel'],
      message: finished ? '转账已取消' : '定时转账已确认，等待到达执行时间',
      scheduled_at: '2099-12-30T04:00:00Z', operation: { note: '隔离验证' },
    });
  }
  if (path.endsWith('/system/time')) {
    return json({ server_time_utc: new Date().toISOString(), business_timezone: 'Asia/Shanghai' });
  }
  if (path.endsWith('/voice/status')) return json({ ready: false, message: '隔离验证' });
  if (path.endsWith('/totp/status')) return json({ enabled: false });
  return json([]);
});

async function refreshSecurity() {
  const refreshed = page.waitForResponse(response => response.url().endsWith('/security/status'));
  await page.evaluate(() => window.dispatchEvent(new Event('bank-security-changed')));
  await (await refreshed).finished();
  await page.evaluate(() => new Promise(requestAnimationFrame));
}

try {
  await page.goto(process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:3000/');
  await page.locator('.nova-workbench-covered').waitFor();
  const operation = page.getByRole('button', { name: '关闭操作提示', exact: true });
  const security = page.getByRole('button', { name: '关闭安全提示', exact: true });
  await operation.waitFor();
  await security.waitFor();
  const operationBox = await operation.boundingBox();
  const securityBox = await security.boundingBox();
  assert.ok(securityBox.y + securityBox.height <= operationBox.y, 'Both close buttons are reachable');

  await operation.click();
  for (let refresh = 0; refresh < 2; refresh++) {
    const response = await page.waitForResponse(result => result.url().endsWith('/tasks/notice-task'));
    await response.finished();
  }
  await page.evaluate(() => new Promise(requestAnimationFrame));
  assert.equal(await operation.count(), 0, 'Repeated task polling should not reopen the notice');
  assert.equal(await security.count(), 1, 'Security notice can be dismissed independently');

  await security.press('Enter');
  await refreshSecurity();
  await refreshSecurity();
  assert.equal(await security.count(), 0, 'A changing countdown should not reopen the same lock');

  finished = true;
  await page.locator('.global-notice').getByText('转账已取消', { exact: true }).waitFor();
  await operation.click();
  await operation.waitFor({ state: 'detached' });

  generation++;
  await refreshSecurity();
  await security.waitFor();
  assert.equal(await operation.count(), 0);
  assert.deepEqual(errors, []);
  console.log('PASS: close buttons stack, duplicate refreshes stay closed, and new task results and lock generations appear.');
} finally {
  await browser.close();
}
