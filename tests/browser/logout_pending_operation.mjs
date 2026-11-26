// This browser regression intercepts every API request.
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const { chromium } = await import(pathToFileURL(process.env.PORTFOLIO_PLAYWRIGHT_MODULE).href);
const browser = await chromium.launch({ executablePath: process.env.PORTFOLIO_BROWSER_EXE });
const origin = process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:3000';
const user = { user_id: 'TEST', name: '模拟用户', phone: '13800000001' };
const conversation = { session_id: 'logout-browser-conversation', title: '退出状态验收' };
const task = {
  task_id: 'logout-browser-transfer',
  state_version: 1,
  plan_version: 1,
  phase: 'WAITING_CONFIRMATION',
  message: '请核对原转账',
  allowed_actions: ['confirm', 'cancel'],
  operation: { from_account: 'A1', to_account: 'A2', amount: 2.34 },
  confirmation_card: { from_account: 'A1', recipient_name: '模拟收款人', amount: 2.34, risk_level: 'yellow' },
};
const ready = {
  ...task, state_version: 2, phase: 'READY', message: '银行已保存原授权', allowed_actions: ['accept', 'cancel'],
};
const reply = '用于核对退出状态的模拟回复。';
const conversationPath = '/bank/nova/conversations';

function gate() {
  let release;
  const waiting = new Promise(resolve => { release = resolve; });
  return { waiting, release };
}

const afterResponse = page => page.evaluate(() => new Promise(resolve => {
  requestAnimationFrame(() => requestAnimationFrame(resolve));
}));
const currentToken = page => page.evaluate(() => localStorage.getItem('token'));

async function logIn(page) {
  await page.getByLabel('手机号', { exact: true }).fill(user.phone);
  await page.getByLabel('密码', { exact: true }).fill('sample-password');
  await page.getByRole('button', { name: '登录 NOVA', exact: true }).click();
  await page.getByRole('button', { name: '退出登录', exact: true }).waitFor();
}

async function withBank(browser) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' });
  page.setDefaultTimeout(10000);
  const cleanupStarted = gate();
  const cleanupResult = gate();
  const confirmStarted = gate();
  const confirmResult = gate();
  const bank = { page, cleanupStarted, cleanupResult, confirmStarted, confirmResult, accepts: 0, expiredToken: null };
  let logins = 0;
  let bankTask = task;

  await page.addInitScript(id => localStorage.setItem('active-task-TEST', id), task.task_id);
  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace(/^\/api\/v1/, '');
    const json = data => route.fulfill({ json: data });
    if (path === '/auth/login') return json({ access_token: 'test-login-' + ++logins, user });
    if (path === '/auth/security/status') return json({ locks: [], trade_locked: false, message: '' });
    if (path === '/system/time') return json({ server_time_utc: new Date().toISOString(), business_timezone: 'Asia/Shanghai' });
    if (path === '/nova/voice/status') return json({ ready: false });
    if (path === '/bills/analysis' || path === '/wealth/asset-summary') return route.fulfill({ status: 503, json: {} });
    if (path === '/nova/execution-queues/' + conversation.session_id) return json(null);
    if (path === '/accounts/TEST/accounts' && bank.expiredToken
        && request.headers().authorization === 'Bearer ' + bank.expiredToken) {
      return route.fulfill({ status: 401, json: { detail: '无效的认证令牌' } });
    }
    if (path === conversationPath && request.method() === 'POST') {
      cleanupStarted.release();
      await cleanupResult.waiting;
      return json({ session_id: 'old-cleanup-result', title: '已结束登录的准备结果' });
    }
    if (path === conversationPath) return json([conversation]);
    if (path === conversationPath + '/' + conversation.session_id) {
      return json({ ...conversation, messages: [{ role: 'assistant', content: reply, request_id: 'test-reply' }] });
    }
    if (path === '/nova/task-sessions/' + conversation.session_id) {
      return json({ session_id: conversation.session_id, session_version: 1, transfer_tasks: [], collection_cards: [] });
    }
    const taskPath = '/tasks/' + task.task_id;
    if (path === taskPath) return json(bankTask);
    if (path === taskPath + '/confirm') {
      bankTask = ready;
      confirmStarted.release();
      await confirmResult.waiting;
      return json(ready);
    }
    if (path === taskPath + '/accept') {
      bank.accepts++;
      return route.fulfill({ status: 500, json: { detail: '验收不执行实际转账' } });
    }
    return json(request.method() === 'GET' ? [] : {});
  });
  await page.goto(origin);
  await logIn(page);
  await page.getByText(reply, { exact: true }).waitFor();
  return bank;
}

async function startLogout(bank) {
  await bank.page.getByRole('button', { name: '退出登录', exact: true }).click();
  await bank.cleanupStarted.waiting;
}

try {
  const first = await withBank(browser);
  await first.page.getByRole('button', { name: '转账与收款', exact: true }).click();
  await first.page.getByRole('button', { name: '确认转账', exact: true }).click();
  await first.confirmStarted.waiting;
  await startLogout(first);
  const confirmed = first.page.waitForResponse(response => response.url().endsWith('/' + task.task_id + '/confirm'));
  first.confirmResult.release();
  await confirmed;
  await afterResponse(first.page);
  assert.equal(first.accepts, 0, 'pending logout must stop a later submission step');
  first.cleanupResult.release();
  await first.page.getByRole('button', { name: '登录 NOVA', exact: true }).waitFor();
  await logIn(first.page);
  await first.page.getByRole('button', { name: '转账与收款', exact: true }).click();
  await first.page.getByRole('button', { name: '继续提交转账', exact: true }).waitFor();
  assert.equal(first.accepts, 0, 'signing in allows explicit recovery of the original authorization');
  await first.page.close();

  const second = await withBank(browser);
  const formerToken = await currentToken(second.page);
  await startLogout(second);
  second.expiredToken = formerToken;
  await second.page.evaluate(() => window.dispatchEvent(new Event('nova-contacts-changed')));
  await logIn(second.page);
  const newToken = await currentToken(second.page);
  assert.ok(newToken && newToken !== formerToken);
  const cleanup = second.page.waitForResponse(response =>
    response.url().endsWith(conversationPath) && response.request().method() === 'POST');
  second.cleanupResult.release();
  await cleanup;
  await afterResponse(second.page);
  assert.equal(await currentToken(second.page), newToken);
  assert.notEqual(await second.page.evaluate(() => localStorage.getItem('nova-next-conversation:TEST')), 'old-cleanup-result');
  await second.page.getByRole('button', { name: '退出登录', exact: true }).waitFor();
  console.log('Pending logout stopped transfer submission and preserved a renewed login and its conversation selection.');
} finally {
  await browser.close();
}
