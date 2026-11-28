import {pathToFileURL} from 'node:url';
import assert from 'node:assert/strict';
const {chromium}=await import(pathToFileURL(process.env.PORTFOLIO_PLAYWRIGHT_MODULE).href);
const browser=await chromium.launch({executablePath:process.env.PORTFOLIO_BROWSER_EXE,headless:true});
const page=await browser.newPage();const errors=[];page.on('pageerror',e=>errors.push(String(e)));
await page.route('**/api/**',route=>route.abort());
try{
 await page.goto(new URL('/tests/cardRefreshHarness.html', process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:3019/').href);
 const title=page.getByLabel('事件名称',{exact:true});const limit=page.getByLabel(/^单笔限额/);const contact=page.getByLabel('测试联系人',{exact:true});
 const starts=page.getByLabel('开始时间',{exact:true});const dailyLimit=page.getByLabel(/^单日限额|^每日限额/);
 await title.fill('本人未提交的日程');await limit.fill('123');await contact.check();
 await page.getByRole('button',{name:'模拟无关刷新',exact:true}).click();
 assert.equal(await title.inputValue(),'本人未提交的日程');assert.equal(await limit.inputValue(),'123');assert.equal(await contact.isChecked(),true);
 await contact.uncheck();await page.getByRole('button',{name:'模拟真实字段更新',exact:true}).click();
 await page.waitForFunction(()=>document.querySelector('input[type="time"]')?.value==='11:30');
 assert.equal(await title.inputValue(),'本人未提交的日程');assert.equal(await limit.inputValue(),'123');
 assert.equal(await starts.inputValue(),'11:30');assert.equal(await dailyLimit.inputValue(),'220');
 assert.equal(await contact.isChecked(),true);
 assert.deepEqual(errors,[]);console.log('PASS: unsaved fields remain local, untouched fields refresh, and saved contact selection updates without bank requests');
}finally{await browser.close();}
