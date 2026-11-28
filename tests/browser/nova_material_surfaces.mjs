// Isolated visual and keyboard checks. All application APIs are intercepted.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { pathToFileURL } from 'node:url';

const { chromium } = await import(pathToFileURL(process.env.PORTFOLIO_PLAYWRIGHT_MODULE).href);
const browser = await chromium.launch({ executablePath: process.env.PORTFOLIO_BROWSER_EXE, headless: true });
const baseline = process.env.NOVA_MATERIAL_BASELINE === '1';
const evidence = process.env.NOVA_VISUAL_EVIDENCE;
if (evidence) await mkdir(evidence, { recursive: true });
const longTitle = '当前会话 · 在工作台继续核对前一段较长的转账与财务安排记录';
const conversation = { session_id: 'surface-fixture', title: longTitle,
  created_at: '2026-11-19T10:00:00Z', updated_at: '2026-11-19T10:00:00Z' };
const tail = '这条是最后一条消息。';
const history = [conversation, ...Array.from({ length: 18 }, (_, index) => ({
  ...conversation, session_id: 'history-' + index, title: '业务记录 ' + (index + 1),
}))];
const recordedReply = [
  '| 交易时间（北京时间） | 类型 | 商户 | 备注 | 金额（元） | 状态 |\n| --- | --- | --- | --- | --- | --- |\n| 2026-11-19 10:30 | 购物 | [花语鲜花店](https://example.com/order) | 经典红玫瑰 × 1 | −¥99.00 | 已完成 |\n| 2026-11-20 09:15 | 退款 | 甜时光蛋糕店 | | ＋¥128.00 | 已退款 |',
  '| 日期 | 收入 | 支出 |\n| --- | --- | --- |\n| 2026-11-19 | ¥560.00 | ¥99.00 |',
  ...Array.from({ length: 32 }, () => '隔离演示中的财务记录，用于检查阅读和滚动。'),
  tail,
].join('\n\n');
const user = { user_id: 'VISUAL-ONLY', name: '演示用户', phone: '00000000000' };
const billResult = {
  version: 1, result_id: 'table-chart', request_id: 'material-test', kind: 'chart-fixture', title: '账单测试',
  summary: '比较同一天的现金流', as_of: conversation.updated_at, scope: [], notices: [], metrics: [], rows: [],
  total: null, has_more: false, target: { section: 'forecast' }, compact_reply: false,
  charts: [{ title: '现金流', type: 'line', series: [
    { name: '基准估计', points: [{ label: '2026-11-19', value_fen: 70000 }] },
    { name: '假设情景', points: [{ label: '2026-11-19', value_fen: 45000 }] },
  ] }],
};
const savedLedger = {
  ...billResult, result_id: 'verified-ledger', request_id: 'ledger-fixture', kind: 'transactions', title: '交易明细',
  summary: '', total: 1, target: { section: 'transactions' }, charts: [], rows: [{
    title: '腾讯视频', description: '2026-11-20 11:43 · 订阅 · 标签：无', badge: '订阅扣费',
    metrics: [{ label: '交易金额', amount_fen: 2500, text: null }], progress: null,
    target: { section: 'transactions', tx_id: 'tx-fixture' },
  }],
};
const ledgerReply = '最近一笔扣费。\n\n| 日期 | 类型 | 对方/商户 | 金额（元） | 备注 |\n| --- | --- | --- | --- | --- |\n| 11-20 | 订阅扣费 | 腾讯视频 | 25.00 | 模拟自动续费 |';
const save = (page, state) => evidence
  ? page.screenshot({ path: `${evidence}/${state}.png`, animations: 'disabled' })
  : Promise.resolve();
const waitMode = (page, expanded) => page.waitForFunction(value => {
  const shell = document.querySelector('.home-workspace');
  return shell?.classList.contains('nova-expanded') === value && !shell.classList.contains('nova-mode-changing');
}, expanded);

async function checkEmptyMotion(page, expanded, trigger = '#nova-toggle') {
  const measurement = await page.evaluate(({ expanded, trigger }) => new Promise(resolve => {
    const elements = {
      panel: document.querySelector('#nova-panel'),
      headline: document.querySelector('.nova-empty h1'),
      composer: document.querySelector('.agent-compose'),
      examples: document.querySelector('.nova-help-toggle'),
      suggestions: document.querySelector('.nova-shortcuts'),
      orb: document.querySelector('.nova-global-orb'),
    };
    const shell = elements.panel.closest('.home-workspace');
    const sample = () => Object.fromEntries(Object.entries(elements).map(([name, element]) => {
      const { left, top, width, height } = element.getBoundingClientRect();
      return [name, { left, top, width, height, opacity: Number(getComputedStyle(element).opacity) }];
    }));
    const frames = [sample()];
    const start = performance.now();
    const collect = now => {
      frames.push(sample());
      const ended = shell.classList.contains('nova-expanded') === expanded && !shell.classList.contains('nova-mode-changing');
      if (ended || now - start > 2000) {
        resolve({ frames, sameExamples: elements.examples === document.querySelector('.nova-help-toggle'),
          sameSuggestions: elements.suggestions === document.querySelector('.nova-shortcuts') });
      } else requestAnimationFrame(collect);
    };
    shell.querySelector(trigger).click();
    requestAnimationFrame(collect);
  }), { expanded, trigger });
  const { frames } = measurement;
  const intermediate = (element, prop) => {
    const ends = [frames[0][element][prop], frames.at(-1)[element][prop]];
    const min = Math.min(...ends), max = Math.max(...ends);
    return frames.filter(frame => frame[element][prop] > min + 1 && frame[element][prop] < max - 1).length;
  };
  assert.ok(measurement.sameExamples, 'Both layouts keep the same example control');
  assert.ok(measurement.sameSuggestions, 'Changing scenes keeps the same shortcut layout');
  assert.ok(intermediate('headline', 'left') >= 3, 'The empty headline follows the panel horizontally');
  assert.ok(intermediate('composer', 'width') >= 3, 'The composer changes width alongside the panel');
  assert.ok(intermediate('suggestions', 'height') >= 3, 'The extra shortcut row opens and closes progressively');
  assert.ok(frames.every(frame => frame.orb.opacity > 0.8), 'The orb never disappears during the panel movement');
}

async function checkFixedToggle(page) {
  const toggle = page.locator('#nova-toggle');
  const initial = await toggle.boundingBox();
  // Use the original coordinates throughout, including while the panel is moving.
  const click = () => page.mouse.click(initial.x + initial.width / 2, initial.y + initial.height / 2);
  for (const expanded of [false, true]) {
    await click();
    await waitMode(page, expanded);
    assert.deepEqual(await toggle.boundingBox(), initial, 'The NOVA toggle must stay under the pointer');
  }
  await click();
  await page.waitForSelector('.nova-docked.nova-mode-changing');
  await click();
  await page.waitForSelector('.nova-expanded.nova-mode-changing');
  await click();
  await waitMode(page, false);
  assert.deepEqual(await toggle.boundingBox(), initial);
  await click();
  await waitMode(page, true);
}

async function checkReverse(page, expanded) {
  const panel = page.locator('#nova-panel');
  const toggle = page.locator('#nova-toggle');
  const start = (await panel.boundingBox()).width;
  const direction = expanded ? -1 : 1;
  await page.evaluate(({ start, direction }) => new Promise(resolve => {
    const panel = document.querySelector('#nova-panel');
    const toggle = document.querySelector('#nova-toggle');
    const started = performance.now();
    function reverse(now) {
      if ((panel.getBoundingClientRect().width - start) * direction > 60) {
        toggle.click();
        resolve();
      } else if (now - started > 2000) resolve();
      else requestAnimationFrame(reverse);
    }
    toggle.click();
    requestAnimationFrame(reverse);
  }), { start, direction });
  await waitMode(page, expanded);
  assert.equal(await toggle.getAttribute('aria-expanded'), String(expanded));
  assert.ok(Math.abs((await panel.boundingBox()).width - start) < 1);
}

try {
  for (const width of [1280, 1600, 2560]) {
    const page = await browser.newPage({ viewport: { width, height: 1000 } });
    const writes = [];
    let availableHistory = history;
    let failCloseAll = true;
    await page.addInitScript(user => {
      localStorage.setItem('token', 'visual-fixture');
      localStorage.setItem('bank-user', JSON.stringify(user));
    }, user);
    await page.route('**/api/**', route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      const json = (value) => route.fulfill({ json: value });
      if (request.method() !== 'GET') writes.push([request.method(), path]);
      if (path.endsWith('/bank/nova/conversations')) {
        if (request.method() === 'DELETE') {
          if (failCloseAll) return route.fulfill({ status: 503, json: {} });
          availableHistory = [];
          return route.fulfill({ status: 204 });
        }
        return json(availableHistory);
      }
      if (path.endsWith('/bank/nova/conversations/surface-fixture')) return json({
        ...conversation, messages: [
          { role: 'assistant', content: ledgerReply, request_id: 'ledger-fixture' },
          { role: 'assistant', content: recordedReply, request_id: 'material-test' },
        ],
      });
      if (path.endsWith('/nova/conversations/surface-fixture/bill-results')) return json([billResult, savedLedger]);
      if (path.endsWith('/system/time')) return json({ server_time_utc: new Date().toISOString() });
      if (path.endsWith('/security/status')) return json({ locks: [], trade_locked: false });
      if (path.endsWith('/voice/status')) return json({ ready: false, message: '语音服务暂不可用，请重试，仍可输入文字。' });
      if (path.includes('/bills/') || path.endsWith('/asset-summary')) return route.fulfill({ status: 503, json: {} });
      if (path.includes('/task-sessions/')) return json({ session_id: conversation.session_id, session_version: 1,
        transfer_tasks: [], collection_cards: [] });
      if (path.includes('/execution-queues/')) return json(null);
      return json(request.method() === 'GET' ? [] : {});
    });
    await page.goto(process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:3000/');
    const toggle = page.locator('#nova-toggle');
    const trigger = page.locator('.nova-history-toggle:visible');
    const menu = page.getByRole('navigation', { name: 'NOVA 对话历史' });
    const viewHistory = page.getByRole('button', { name: '查看历史对话', exact: true });
    async function openHistory() {
      await trigger.press('Enter');
      if (!baseline) await viewHistory.press('Enter');
    }
    const composer = page.locator('.agent-compose');
    const input = composer.getByRole('textbox');
    await waitMode(page, true);
    if (!baseline) {
      await checkFixedToggle(page);
      const account = page.getByRole('button', { name: '账户菜单' });
      const support = page.getByRole('button', { name: '人工客服' });
      assert.equal(await support.getAttribute('title'), '人工客服');
      assert.equal(await support.isDisabled(), true);
      await account.click();
      await page.getByRole('button', { name: '绑定验证器', exact: true }).waitFor();
      await page.getByRole('button', { name: '退出登录', exact: true }).waitFor();
      if (width === 1600) await save(page, '1600-account-menu');
      await trigger.click();
      assert.equal(await account.getAttribute('aria-expanded'), 'false');
      await page.getByRole('button', { name: '新建对话', exact: true }).waitFor();
      await viewHistory.waitFor();
      if (width === 1600) await save(page, '1600-conversation-menu');
      await page.keyboard.press('Escape');
      assert.equal(await trigger.getAttribute('aria-expanded'), 'false');
      await account.click();
      await page.getByRole('button', { name: '绑定验证器', exact: true }).click();
      await page.getByRole('dialog', { name: '绑定验证器' }).waitFor();
      await page.keyboard.press('Escape');
    }
    if ((width === 1600 && evidence) || !baseline) {
      await page.evaluate(id => localStorage.setItem('nova-next-conversation:' + id, ''), user.user_id);
      await page.reload();
      const examples = page.getByRole('button', { name: '更多示例', exact: true });
      await examples.waitFor();
      if (width === 1600) await save(page, '1600-expanded-empty');
      if (baseline) await toggle.click();
      else {
        const exampleGeometry = () => examples.evaluate(button => {
          const input = button.closest('.nova-composer-row').querySelector('.agent-compose input');
          const style = getComputedStyle(button);
          const bounds = element => {
            const { x, y, width, height } = element.getBoundingClientRect();
            return [x, y, width, height];
          };
          return { button: bounds(button), input: bounds(input), border: style.borderTopWidth, glass: style.backgroundImage };
        });
        const resting = await exampleGeometry();
        assert.equal(resting.border, '1px');
        assert.match(resting.glass, /gradient/);
        await examples.hover();
        await examples.evaluate(button => Promise.allSettled(button.getAnimations().map(animation => animation.finished)));
        assert.deepEqual(await exampleGeometry(), resting);
        await page.mouse.down();
        try {
          assert.deepEqual(await exampleGeometry(), resting);
        } finally {
          await page.mouse.move(12, 12);
          await page.mouse.up();
        }
        await page.locator('.nova-global-orb[data-ready="true"]').waitFor();
        await page.waitForFunction(() => Number(getComputedStyle(document.querySelector('.nova-global-orb')).opacity) > .9);
        assert.equal(await toggle.getAttribute('title'), '收起NOVA');
        await checkEmptyMotion(page, false);
      }
      await waitMode(page, false);
      if (width === 1600) await save(page, '1600-docked-empty');
      if (!baseline) {
        if (width === 1600) await checkReverse(page, false);
        await checkEmptyMotion(page, true);
        if (width === 1600) {
          await checkReverse(page, true);
          await checkEmptyMotion(page, false, '.bank-sidebar [data-destination="transfer"]');
          await page.getByRole('group', { name: '快捷提问', exact: true }).waitFor();
        }
      }
      await page.reload();
      await waitMode(page, true);
    }
    await input.waitFor();
    await page.getByText(tail, { exact: true }).waitFor();
    if (!baseline) {
      const verifiedLedger = page.getByRole('region', { name: '已核实流水' });
      await verifiedLedger.waitFor();
      assert.match(await verifiedLedger.getByRole('rowheader').first().textContent(), /2026-11-20 11:43 ·/);
      const originalLedger = page.getByText('查看原回复的流水表', { exact: true });
      await originalLedger.waitFor();
      assert.equal(await originalLedger.evaluate(summary => summary.parentElement.open), false);
      await originalLedger.click();
      assert.match(await originalLedger.locator('..').getByRole('rowheader').first().textContent(), /日期 11-20/);
      await originalLedger.click();
      const tables = page.getByRole('region', { name: '回答数据表格' });
      const records = tables.first();
      const merchant = records.getByRole('rowheader').first();
      assert.deepEqual(await records.getByRole('columnheader').allTextContents(), ['商户', '金额（元）', '状态']);
      assert.match(await merchant.textContent(), /2026-11-19 10:30/);
      assert.match(await merchant.textContent(), /购物/);
      assert.match(await merchant.textContent(), /经典红玫瑰 × 1/);
      assert.equal(await merchant.getByRole('link', { name: '花语鲜花店' }).getAttribute('href'), 'https://example.com/order');
      assert.equal(await records.getByRole('rowheader').last().locator('.nova-result-metadata').getByText('备注').count(), 0);
      const amount = records.getByRole('cell', { name: '−¥99.00', exact: true });
      assert.equal(await amount.evaluate(cell => getComputedStyle(cell).textAlign), 'end');
      assert.deepEqual(await tables.last().getByRole('columnheader').allTextContents(), ['日期', '收入', '支出']);
      if (width === 1600 && evidence) await records.screenshot({ path: `${evidence}/record-table.png` });
      await records.focus();
      await page.keyboard.press('Tab');
      assert.equal(await merchant.getByRole('link').evaluate(link => document.activeElement === link), true);
      await page.keyboard.press('Shift+Tab');
      assert.equal(await records.evaluate(element => document.activeElement === element && element.matches(':focus-visible')), true);
      const chartToggle = page.getByText('查看图表数据', { exact: true });
      await chartToggle.click();
      const chartData = page.getByRole('region', { name: '现金流图表数据' });
      assert.deepEqual(await chartData.getByRole('columnheader').allTextContents(), ['日期', '基准估计', '假设情景']);
      assert.equal(await chartData.getByRole('rowheader').first().textContent(), '2026-11-19');
      await chartToggle.click();
    }
    for (const expanded of [true, false]) {
      if (await toggle.getAttribute('aria-expanded') !== String(expanded)) await toggle.click();
      await waitMode(page, expanded);
      const label = width + (expanded ? '-expanded' : '-docked');
      if (!baseline) {
        const offset = await toggle.evaluate(button => {
          const border = button.getBoundingClientRect();
          const text = button.querySelector('svg').getBoundingClientRect();
          return {
            x: text.x + text.width / 2 - border.x - border.width / 2,
            y: text.y + text.height / 2 - border.y - border.height / 2,
          };
        });
        assert.ok(Math.abs(offset.x) <= .5 && Math.abs(offset.y) <= .5, `NOVA toggle icon offset: ${JSON.stringify(offset)}`);
      }
      await save(page, label);
      const draft = '还没有发送的话';
      await input.fill(draft);
      const before = writes.slice();
      await trigger.focus();
      await openHistory();
      await menu.waitFor();
      const long = menu.getByRole('button', { name: longTitle, exact: true });
      const remove = menu.getByRole('button', { name: '删除对话：' + longTitle, exact: true });
      await long.waitFor();
      await save(page, label + '-history');
      const bounds = await menu.boundingBox();
      assert.ok(bounds.x >= 0 && bounds.x + bounds.width <= width && bounds.y + bounds.height <= 1000);
      if (baseline) { await trigger.click(); continue; }
      assert.equal(await trigger.getAttribute('title'), null);
      const short = menu.getByRole('button', { name: '业务记录 1', exact: true });
      await short.hover();
      assert.equal(await short.getAttribute('title'), null);
      await long.hover();
      assert.equal(await long.getAttribute('title'), longTitle);
      assert.ok(await menu.evaluate(element => {
        const bar = element.closest('.bank-topbar');
        const orb = document.querySelector('.nova-global-orb');
        return Number(getComputedStyle(bar).zIndex) > Number(getComputedStyle(orb).zIndex);
      }), 'The history layer is above the orb');
      assert.equal(await long.getAttribute('aria-current'), 'true');
      const last = menu.getByRole('button', { name: '删除对话：业务记录 18', exact: true });
      await last.focus();
      assert.ok(await last.evaluate(element => {
        const menu = element.closest('nav').getBoundingClientRect();
        const row = element.getBoundingClientRect();
        return row.bottom <= menu.bottom + 1 && row.top >= menu.top - 1;
      }));
      await page.keyboard.press('Escape');
      assert.equal(await trigger.getAttribute('aria-expanded'), 'false');
      assert.equal(await trigger.evaluate(element => document.activeElement === element), true);
      await openHistory();
      await remove.focus();
      await page.keyboard.press('Enter');
      const confirm = page.getByRole('dialog', { name: '永久移除这段对话？' });
      await confirm.waitFor();
      await page.keyboard.press('Escape');
      await confirm.waitFor({ state: 'detached' });
      await page.waitForFunction(() => document.activeElement === document.querySelector('.nova-history-toggle'));
      assert.equal(await input.inputValue(), draft);
      assert.deepEqual(writes, before);
      assert.match(await composer.evaluate(element => getComputedStyle(element).backdropFilter), /blur/);
      await page.emulateMedia({ forcedColors: 'active' });
      assert.equal(await composer.evaluate(element => getComputedStyle(element).backdropFilter), 'none');
      await openHistory();
      assert.equal(await menu.evaluate(element => getComputedStyle(element).backdropFilter), 'none');
      await save(page, label + '-forced-colors');
      await page.keyboard.press('Escape');
      await page.emulateMedia({ forcedColors: 'none' });
      const geometry = await page.locator('.agent-body').evaluate((body, tail) => {
        const last = [...body.querySelectorAll('p')].find(p => p.textContent === tail);
        const form = body.closest('.agent-panel').querySelector('.agent-compose');
        body.scrollTop = body.scrollHeight;
        return { last: last?.getBoundingClientRect().bottom, input: form.getBoundingClientRect().top };
      }, tail);
      assert.ok(geometry.last < geometry.input, 'The last visible message clears the floating input');
      await save(page, label + '-scroll-end');
    }
    if (!baseline && width === 1600) {
      const beforeCloseAll = writes.length;
      const closeAll = menu.getByRole('button', { name: '关闭所有对话', exact: true });
      await openHistory();
      const dismiss = menu.getByRole('button', { name: '关闭历史对话窗口' });
      const [dismissBox, closeBox] = await Promise.all([dismiss.boundingBox(), closeAll.boundingBox()]);
      assert.ok(dismissBox.x < closeBox.x && Math.abs(dismissBox.y - closeBox.y) < 4);
      await dismiss.click();
      assert.equal(await trigger.evaluate(element => document.activeElement === element), true);
      await openHistory();
      await closeAll.press('Enter');
      const confirmAll = page.getByRole('dialog', { name: '关闭所有对话？' });
      await confirmAll.waitFor();
      await page.keyboard.press('Escape');
      await confirmAll.waitFor({ state: 'detached' });
      await page.waitForFunction(() => document.activeElement === document.querySelector('.nova-history-toggle'));
      assert.deepEqual(writes.slice(beforeCloseAll), []);
      assert.equal(await input.inputValue(), '还没有发送的话');

      await openHistory();
      await closeAll.click();
      await confirmAll.getByRole('button', { name: '确认关闭所有对话' }).click();
      await page.getByText('关闭所有对话失败，请稍后重试。', { exact: true }).waitFor();
      assert.equal(await input.inputValue(), '还没有发送的话');
      await openHistory();
      assert.ok(await menu.getByRole('button', { name: longTitle, exact: true }).isVisible());

      failCloseAll = false;
      await closeAll.click();
      await confirmAll.getByRole('button', { name: '确认关闭所有对话' }).click();
      await page.getByText('今天想办理什么？', { exact: true }).waitFor();
      assert.equal(await input.inputValue(), '');
      assert.equal(await page.getByText(tail, { exact: true }).count(), 0);
      assert.deepEqual(writes.slice(beforeCloseAll), Array(2).fill(['DELETE', '/api/v1/bank/nova/conversations']));
      await openHistory();
      assert.equal(await closeAll.isDisabled(), true);
      assert.ok(await menu.getByText('暂无历史对话').isVisible());
      assert.equal(await menu.locator('.nova-history-item').count(), 0);
    }
    await page.close();
  }
  console.log(baseline ? 'Captured baseline' : 'PASS: materials, history keyboard, scroll clearance, and close all');
} finally {
  await browser.close();
}
