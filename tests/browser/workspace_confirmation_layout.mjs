// Layout regression only: all APIs intercepted; no bank writes or model calls.
import {pathToFileURL} from 'node:url';
import {mkdir} from 'node:fs/promises';
import assert from 'node:assert/strict';
const {chromium}=await import(pathToFileURL(process.env.PORTFOLIO_PLAYWRIGHT_MODULE).href);
const browser=await chromium.launch({
  executablePath:process.env.PORTFOLIO_BROWSER_EXE,headless:true,
  args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream'],
});
await mkdir('.deps/workspace-redesign',{recursive:true});
const account={account_id:'A1',account_type:'savings',card_number:'622200001111',balance:5000,available_fen:500000,held_fen:0,daily_transfer_used:0,daily_transfer_limit:50000};
const assetSummary={
  schema_version:'wealth-asset-summary-v1',asset_scope_id:'fixture',account_ids:['A1'],snapshot_id:'initial',
  as_of:'2026-11-19T00:00:00Z',business_at:'2026-11-19T00:00:00Z',cash_balance_fen:500000,held_fen:0,
  available_cash_fen:500000,positions_market_value_fen:0,redemption_receivable_fen:0,
  total_assets_fen:500000,valuation_complete:true,missing_fields:[],data_source:'fixture',
};
const task={task_id:'layout-task',phase:'AWAITING_CONFIRMATION',message:'请核对转账信息并确认',state_version:1,allowed_actions:['confirm','cancel'],operation:{from_account:'A1',to_account:'A2',amount:15,note:'布局验证'},confirmation_card:{from_account:'A1',recipient_name:'演示收款人',amount:15,note:'布局验证',risk_level:'yellow'}};
const cards=Array.from({length:4},(_,i)=>({card_id:'C'+i,account_id:'A1',account_label:'演示账户',card_type:'DEBIT',is_virtual:true,card_number:'62220000'+i,status:'ACTIVE',single_txn_limit_fen:10000,daily_txn_limit_fen:50000,online_enabled:true,atm_enabled:true,overseas_enabled:false,contactless_enabled:true}));
const subscriptions=Array.from({length:5},(_,i)=>({subscription_id:'S'+i,merchant_name:'演示订阅'+i,debit_account_id:'A1',debit_account_label:'演示账户',amount:15,amount_fen:1500,currency:'CNY',billing_cycle:'MONTHLY',status:'ACTIVE',next_charge_at:'2026-11-15T00:00:00Z'}));
const payment={payment_request_id:'R1',payer_user_id:'LAYOUT',requester_user_id:'SHOP',requester_name:'测试花店',amount:15,status:'ACCEPTED',created_at:'2026-11-15T00:00:00Z',state_version:2};
const pendingCakeOrder={order_id:'ORDER-R1',product_name:'测试蛋糕',quantity:1,total:15,status:'PENDING_PAYMENT',payment_request_id:'R1',created_at:'2026-11-15T00:00:00Z'};
const paymentTask={...task,task_id:'payment-task'};
const auditEvent={event_id:'E1',domain:'transfer',action:'confirm',phase:'authorizing',outcome:'success',actor_type:'user',actor_id:'LAYOUT',subject_user_id:'LAYOUT',permission_level:'yellow',occurred_at:'2026-11-15T00:00:00Z',trace_id:'TRACE',facts:{},objects:[],legacy:false};
const auditPage={items:[auditEvent],audit_health:{status:'ok',fallback_count:0}};
const context={selected:'ctx',version:1,items:[{context_id:'ctx',account_id:'A1',dataset_key:'real-public-paper-v1:fixture',run_state:'ACTIVE'}]};
const fund={product_id:'000015',version:1,name:'测试用债券基金'};
const tieredFund={product_id:'000016',version:1,name:'按持有期计费的债券基金'};
const position={
  object_type:'positions',position_key:`A1:${fund.product_id}:${fund.version}`,account_id:'A1',
  product_id:fund.product_id,product_version:fund.version,product_name:fund.name,disclosure_version:1,
  units:'100.0000',redeemable_units:'100.0000',locked_units:'0.0000',held_units:'0.0000',
  market_value_fen:10800,unrealized_pnl_fen:800,cost_fen:10000,nav:'1.08',nav_date:'2026-11-18',lots:[],lot_ids:[],
};
const secondPosition={...position,position_key:`A1:${tieredFund.product_id}:${tieredFund.version}`,
  product_id:tieredFund.product_id,product_version:tieredFund.version,product_name:tieredFund.name};
const redemptionInputs=[
  ['units','5.0001',{units:'5.0001'}],
  ['market_value','12.34',{market_value_fen:1234}],
  ['holding_ratio','25.123456',{holding_ratio:'0.25123456'}],
];
const candidateShare={
  product_id:fund.product_id,product_version:fund.version,disclosure_version:1,share_class:'A',product_risk_level:2,
  tradable:true,status:'on_sale',min_amount_fen:10000,fees:{purchase_fee_rate:'0',sales_service_fee_rate:'0',redemption_fee_rules:null},
  performance:{one_year:{metric:'nav_change',status:'unavailable',value_percent:null,reason:null,start_date:null,end_date:null,source:null},
    latest_day:{metric:'nav_change',status:'unavailable',value_percent:null,reason:null,nav_date:null,previous_nav_date:null}},
  detail_ref:fund.product_id,data_source:null,data_as_of:null,
};
const fundCharts=Object.fromEntries([['1m','1.00','2026-10-19'],['3m','3.00','2026-08-19'],['1y','8.00','2025-11-19']].map(([period,change,start])=>[period,{
  window_start:start,window_end:'2026-11-18',points:[{date:start,nav:'1.00'},{date:'2026-11-18',nav:'1.08'}],
  metrics:{nav_change:{value_percent:change},max_drawdown:{value_percent:'0.00'},volatility:{value_percent:'1.50'}},quality_flags:[],
}]));
const finishedTask={task_id:'schedule-finished',task_type:'custom',description:'已完成任务样例',scheduled_at:'2026-11-15T00:00:00Z',status:'FINISHED',completed:true};
const billTotals={
  inflow_fen:0,outflow_fen:0,net_inflow_fen:0,consumption_fen:0,refund_fen:0,
  linked_refund_fen:0,unlinked_refund_fen:0,net_consumption_fen:0,transfer_in_fen:0,transfer_out_fen:0,count:0,
};
const billReport={
  as_of:'2026-11-19T00:00:00Z',previous_start:'2026-10-01T00:00:00Z',previous_end_exclusive:'2026-10-19T00:00:00Z',
  partial:true,totals:billTotals,previous_totals:billTotals,change_fen:0,change_percent:null,
  change_explanation:{total_change_fen:0,frequency_effect_fen:0,unit_amount_effect_fen:0,entry_exit_effect_fen:0,drivers:[],notices:[]},
  categories:[],trend:[],anomalies:[
    {anomaly_id:'pending',review_status:'pending',title:'待核对样例',reason:'金额变化',tx_ids:[]},
    {anomaly_id:'reviewed',review_status:'normal',title:'已核对样例',reason:'已确认本人消费',tx_ids:[]},
  ],report:[],notices:[
    '仅统计已完成交易。','退款按到账期计入。','理财申购和赎回不计入消费原额。','北京时间划分账期。',
    '全部账户汇总排除可确认的本人账户互转，单账户报告保留转入和转出。未关联退款单列，不改写原账期。',
    '消费样本不足 5 笔时，检查固定大额和疑似重复扣费。',
  ],
};
const billAction={action_id:'BILL-HANDOFF',request_id:'REQ',session_id:'LAYOUT-SESSION',status:'pending',
  title:'核对原预算修改',lines:['原任务预览'],notice:'模拟验收',expires_at:'2099-12-31T00:00:00Z',
  target:{section:'budgets',budget_month:'2026-11'},
};
const questionnaire={
  version:'q1',profile_version:1,daily_limit:null,rolling_year_limit:null,
  questions:Array.from({length:9},(_,index)=>({id:'q'+index,title:'风险问题 '+(index+1),options:['答案一','答案二']})),
};
const rect=async locator=>{const r=await locator.boundingBox();assert.ok(r);return r;};
const hoverTab=async tab=>{
  await tab.hover();
  await tab.evaluate(async element=>{
    await new Promise(requestAnimationFrame);
    await Promise.allSettled(element.getAnimations().map(animation=>animation.finished));
  });
};
const hoverContrast=async control=>{
  await hoverTab(control);
  return control.evaluate(element=>{
    const style=getComputedStyle(element);
    const luminance=value=>value.match(/\d+/g).slice(0,3).map(Number).map(channel=>{
      const srgb=channel/255;
      return srgb<=0.04045?srgb/12.92:((srgb+0.055)/1.055)**2.4;
    }).reduce((total,channel,index)=>total+channel*[0.2126,0.7152,0.0722][index],0);
    const levels=[luminance(style.color),luminance(style.backgroundColor)];
    return (Math.max(...levels)+0.05)/(Math.min(...levels)+0.05);
  });
};
try{
 for(const width of [2560,1600,1280]){
  const page=await browser.newPage({viewport:{width,height:1000}});const errors=[],writes=[];
  let voiceReady=true;
  let riskAssessment=null;
  let billGate,assetGate,auditGate,returnsGate,calendarGate,cancellationPreviewGate,billFailure=false,spend=0,assets=assetSummary;
  const calendarItems=[{
    event_id:'calendar-before',title:'已加载日程',description:'布局验证',location:'',
    starts_at:new Date().toISOString(),ends_at:null,all_day:false,recurring:false,source:'manual',
  }];
  page.on('pageerror',e=>errors.push(String(e)));
  await page.addInitScript(()=>{localStorage.setItem('token','layout-only');localStorage.setItem('bank-user',JSON.stringify({user_id:'LAYOUT',name:'演示',phone:'00000000000'}));if(!localStorage.getItem('active-task-LAYOUT')&&!localStorage.getItem('transfer-session-LAYOUT'))localStorage.setItem('active-task-LAYOUT','layout-task');});
  await page.route('**/api/**',async route=>{
   const r=route.request(),p=new URL(r.url()).pathname;
   const json=data=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(data)});
   if(r.method()!=='GET')writes.push(p);
   if(p.endsWith('/security/status'))return json({locks:[],trade_locked:false,message:''});
   if(p.endsWith('/system/time'))return json({server_time_utc:new Date().toISOString(),business_timezone:'Asia/Shanghai'});
   if(p.endsWith('/voice/status'))return json({ready:voiceReady,message:voiceReady?'':'测试语音服务暂不可用'});
   if(p.endsWith('/voice/transcriptions'))return json({text:'看看我的账户余额'});
   if(p.endsWith('/bills/analysis')){
    const query=Object.fromEntries(new URL(r.url()).searchParams);
    await billGate;
    if(billFailure)return route.fulfill({status:503,contentType:'application/json',body:'{}'});
    return json({...billReport,query,totals:{...billTotals,consumption_fen:spend,net_consumption_fen:spend}});
   }
   if(p.endsWith('/asset-summary')){await assetGate;return json(assets);}
   if(p.includes('/bills/'))return route.fulfill({status:503,contentType:'application/json',body:'{}'});
   if(p.endsWith('/payment-requests'))return json([payment]);
   if(p.endsWith('/cake-shop/orders'))return json([pendingCakeOrder]);
   if(p.endsWith('/payment-requests/R1/accept'))return json(paymentTask);
   if(p.endsWith('/bill-actions/BILL-HANDOFF/decision')){
     assert.equal(r.postDataJSON().decision,'confirm');
     return json({...billAction,status:'completed'});
   }
   if(p.endsWith('/tasks/payment-task'))return json(paymentTask);
   if(p.endsWith('/tasks/payment-task/confirm'))return json({...paymentTask,phase:'FINISHED',allowed_actions:[],message:'模拟付款已确认'});
   if(p.includes('/audit/')){await auditGate;return json(auditPage);}
   if(p.endsWith('/calendar/events')){
     if(r.method()==='POST'){
       const created={...calendarItems[0],...r.postDataJSON(),event_id:'calendar-after'};
       calendarItems.push(created);
       return json(created);
     }
     await calendarGate;return json(calendarItems);
   }
   if(p.endsWith('/scheduled-tasks'))return json({items:[finishedTask]});
   if(p.endsWith('/wealth/contexts'))return json(context);
   if(p.endsWith('/wealth/products'))return json([fund,tieredFund]);
   if(p.endsWith('/wealth/actions')){
     const action=r.postDataJSON();
     const reply={action:action.action,status:'ok',context_id:'ctx',session_id:'layout-wealth',session_version:1,
       required_fields:[],allowed_actions:[],message:'查询完成'};
     if(action.action==='list_positions')return json({...reply,data:{
       table_data:{object_type:'positions',scope_key:'fixture',rows:[position,secondPosition]},snapshot_id:'layout-holdings',
     }});
     if(action.action==='recommend_products')return json({...reply,data:{status:'ok',filter:action.params.filter,bucket:null,
       items:[{family_id:'layout-fund',name:fund.name,bucket:'stable',reason:'产品匹配',reason_codes:[],
         evidence:{fixture_only:false,one_year_sharpe:{[fund.product_id]:-0.25}},share_classes:[candidateShare]}],
     }});
     if(action.action==='compare_products')return json({...reply,data:[fund,tieredFund].map(product=>({
       ...product,product_risk_level:2,rules:{min_amount_fen:10000,purchase_fee_rate:'0',redeem_fee_bands:[{rate:'0'}]},
       disclosure:{fees:'赎回费率 0%'},
     }))});
     assert.equal(action.action,'show_product_detail');
     assert.ok([fund.product_id,tieredFund.product_id].includes(action.params.product_id));
     const tiered=action.params.product_id===tieredFund.product_id;
     return json({...reply,data:{
       ...(tiered?tieredFund:fund),underlying_source_kind:'real',category:'bond',risk_level:2,one_year_sharpe:{value:-0.25},
       latest_nav:{nav:'1.08',date:'2026-11-18'},rules:{min_amount_fen:10000,holding_days:0,cash_business_days:2,
         purchase_fee_rate:'0',sales_service_fee_rate:'0',redeem_fee_bands:tiered?[{days_lt:7,rate:'0.015'},{days_lt:1000000,rate:'0'}]:[{days_lt:1000000,rate:'0'}]},
       ...(tiered?{source:{title:'原始说明书',url:'https://example.invalid/fund.pdf'}}:{}),
       charts:fundCharts,chart:fundCharts['1y'],
     }});
   }
   if(p.endsWith('/wealth/redemptions/prepare')){
     const {items,request_id}=r.postDataJSON();
     assert.match(request_id,/^WR/);
     assert.equal(items.length,1);
     const input=items[0];
     const expected=redemptionInputs.find(([mode])=>mode===input.input_mode);
     assert.ok(expected);
     assert.deepEqual(input,{
       schema_version:'wealth-redemption-request-v1',context_id:'ctx',position_key:position.position_key,
       input_mode:expected[0],...expected[2],
       ...(r.headers()['x-nova-wealth-task']?{redemption_mode:'quick'}:{}),
     });
     return json({plan:{plan_id:'layout-redemption',version:1,status:'AWAITING_CONFIRMATION',items:[]},preview:null});
   }
   if(p.endsWith('/wealth/questionnaire'))return json(questionnaire);
   if(p.endsWith('/wealth/assessments/current'))return json(riskAssessment);
   if(p.endsWith('/wealth/assessments') && r.method()==='POST'){
     const payload=r.postDataJSON();
     assert.equal(payload.adult,true);
     assert.equal(payload.full_capacity,true);
     assert.deepEqual(payload.answers,Object.fromEntries(questionnaire.questions.map(({id})=>[id,0])));
     riskAssessment={assessment_id:'assessment-fixture',capacity_level:3,confirmed:false,purchase_allowed:true,expires_at:'2099-12-31T00:00:00Z'};
     return json(riskAssessment);
   }
   if(p.endsWith('/wealth/assessments/assessment-fixture/confirm')){
     riskAssessment={...riskAssessment,confirmed:true};
     return json(riskAssessment);
   }
   if(p.endsWith('/wealth/assets'))return json({
     context_id:'ctx',cash:[],lots:[],orders:[],receivable_fen:0,business_at:'2026-11-19T00:00:00Z',
     asset_summary:{asset_scope_id:'fixture',total_assets_fen:0},
   });
   if(p.endsWith('/wealth/returns')){
     await returnsGate;
     return json({asset_scope_id:'fixture',performance:{
       start_date:'2026-11-16',end_date:'2026-11-17',amount_fen:100,rate_percent:'0.25',points:[],
     }});
   }
   if(p.endsWith('/wealth/tasks'))return json({items:[]});
   if(p.endsWith('/wealth/plans/fixture-original/progress'))return json({plan_id:'fixture-original',version:1,stage:'BUY',status:'COMPLETED',items:[],next_action:'原方案已完成'});
   if(p.endsWith('/accounts/LAYOUT/accounts'))return json([account]);
   if(p.endsWith('/tasks/layout-task'))return json(task);
   if(p.endsWith('/tasks/conversations/legacy-fixture'))return json({task:{...task,task_id:'legacy-transfer',message:'旧会话中的原转账任务',allowed_actions:['confirm','cancel','modify']}});
   if(p.endsWith('/transactions/history'))return json(Array.from({length:7},(_,i)=>({tx_id:'T'+i,type:'transfer_out',amount:15,status:'SUCCESS',timestamp:'2026-10-30T12:00:00Z',counterparty:'演示对方',note:'演示流水'})));
   if(p.endsWith('/subscriptions'))return json(subscriptions);
   if(p.endsWith('/cancel-preview')){await cancellationPreviewGate;return json({subscription:subscriptions[0],confirmation_token:'preview-only',expires_at:'2026-11-01T00:00:00Z'});}
   if(p.endsWith('/cards/operations'))return json({operation_id:'OP',action:'card_lock',card_id:'C0',permission_level:'yellow',message:'演示确认',changes:[],expires_at:'2026-11-01T00:00:00Z',allowed_actions:['confirm','cancel']});
   if(p.endsWith('/cards'))return json(cards);
   if(p.endsWith('/totp/status'))return json({enabled:false});
   return json(r.method()==='GET'?[]:{});
  });
  await page.goto(process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:3000/');
  const toggle=page.locator('#nova-toggle');await toggle.waitFor();
  if((await toggle.innerText()).includes('收起'))await toggle.click();
  await page.locator('.bank-sidebar [data-destination="home"]').click();
  const ledger=page.locator('.overview-ledger');await ledger.waitFor();
  await page.waitForFunction(()=>!document.querySelector('.nova-mode-changing'));
  const workspaceGeometry=()=>page.evaluate(async()=>{
    const panel=document.querySelector('#nova-panel');
    await Promise.allSettled(panel.getAnimations().map(animation=>animation.finished));
    const pane=panel.getBoundingClientRect();
    const content=document.querySelector('.workspace-content').getBoundingClientRect();
    return {panel:[pane.left,pane.width],work:[content.left,content.width],gutter:innerWidth-document.documentElement.clientWidth};
  });
  const dockedGeometry=await workspaceGeometry();
  assert.equal(dockedGeometry.gutter,0);
  if(width===1600){
    const novaPanel=page.locator('#nova-panel');
    const workbench=page.locator('.workspace-content');
    assert.equal(await toggle.evaluate(button=>getComputedStyle(button).borderRadius),'999px');
    assert.equal(await page.locator('.bank-sidebar nav button').first().evaluate(button=>getComputedStyle(button).borderRadius),'12px');
    for(const [expanded, trigger] of [
      [true, '#nova-toggle'],
      [false, '#nova-toggle'],
      [true, '#nova-toggle'],
      [false, '.bank-sidebar [data-destination="transfer"]'],
    ]){
      const before=await rect(novaPanel);
      const beforeWorkbench=await rect(workbench);
      const header=novaPanel.locator('.agent-head');
      const beforeHeader=await rect(header);
      assert.match(await header.locator(':scope > div').evaluate(title=>getComputedStyle(title).transitionProperty),/\bopacity\b/);
      const frames=await page.evaluate(({expected, trigger})=>new Promise(resolve=>{
        const panel=document.querySelector('#nova-panel');
        const header=panel.querySelector('.agent-head');
        const app=panel.closest('.home-workspace');
        const workbench=app.querySelector('.workspace-content');
        const started=performance.now();
        const bounds=[];
        const sample=()=>{
          const {left,right}=panel.getBoundingClientRect();
          bounds.push({left,right,headerHeight:header.getBoundingClientRect().height,
            mask:getComputedStyle(header).backgroundColor,
            titleOpacity:Number(getComputedStyle(header.firstElementChild).opacity),
            workspaceTitleOpacity:Number(getComputedStyle(app.querySelector('.bank-topbar > div:first-child')).opacity),
            workbenchTop:workbench.getBoundingClientRect().top,
            workbenchVisibility:getComputedStyle(workbench).visibility});
          if((app.classList.contains('nova-expanded')===expected&&!app.classList.contains('nova-mode-changing'))
            ||performance.now()-started>2000){
            resolve(bounds);
          }else{
            requestAnimationFrame(sample);
          }
        };
        document.querySelector(trigger).click();
        requestAnimationFrame(sample);
      }),{expected:expanded, trigger});
      assert.equal(await toggle.getAttribute('aria-expanded'),String(expanded));
      const after=await rect(novaPanel);
      const afterHeader=await rect(header);
      const min=Math.min(before.x,after.x), max=Math.max(before.x,after.x);
      assert.ok(max-min>100,'NOVA changes width');
      assert.ok(frames.filter(frame=>frame.left>min+1&&frame.left<max-1).length>=2,
        `NOVA background must traverse intermediate positions when ${expanded?'opening':'closing'}`);
      assert.ok(frames.every(frame=>Math.abs(frame.right-width)<1),'NOVA stays against the right edge during motion');
      assert.ok(frames.some(frame=>frame.headerHeight>Math.min(beforeHeader.height,afterHeader.height)+1
        &&frame.headerHeight<Math.max(beforeHeader.height,afterHeader.height)-1),'The header mask follows intermediate layout positions');
      assert.ok(frames.every(frame=>frame.mask!=='rgba(0, 0, 0, 0)'),'The mask remains visible throughout');
      assert.ok(frames.some(frame=>frame.titleOpacity<0.8),'The heading is hidden during the move');
      if (!expanded) {
        assert.ok(frames.some(frame=>Math.abs(frame.left-before.x)<1 && frame.workspaceTitleOpacity<0.8),
          `${trigger}: the top title fades before the expanded panel moves`);
      }
      if(expanded){
        const uncovered=frames.filter(frame=>frame.left>after.x+2);
        assert.ok(uncovered.every(frame=>frame.workbenchVisibility==='visible'),
          'The workbench stays visible until NOVA covers it');
        assert.ok(uncovered.every(frame=>Math.abs(frame.workbenchTop-beforeWorkbench.y)<1),
          'The exposed workbench stays in place during expansion');
      }
      assert.equal(await workbench.evaluate(element=>getComputedStyle(element).visibility),expanded?'hidden':'visible');
    }
    await page.locator('.bank-sidebar [data-destination="home"]').click();
    await ledger.waitFor();
    assert.deepEqual(await workspaceGeometry(),dockedGeometry);
    await page.emulateMedia({reducedMotion:'reduce'});
    await toggle.click();
    assert.equal(await toggle.getAttribute('aria-expanded'),'true');
    assert.equal(await workbench.evaluate(element=>getComputedStyle(element).visibility),'hidden');
    assert.equal(await novaPanel.evaluate(panel=>getComputedStyle(panel).transitionDuration),'0s');
    await toggle.click();
    assert.equal(await toggle.getAttribute('aria-expanded'),'false');
    await page.emulateMedia({reducedMotion:null});
  }
  const homeLayout=await page.evaluate(()=>{
    const bounds = element => element.getBoundingClientRect().toJSON();
    const overview = document.querySelector('.financial-overview');
    const [left,right] = [...overview.children].map(bounds);
    return {left,right,ledger:bounds(document.querySelector('.overview-ledger'))};
  });
  const overviewPanels=page.locator('.financial-overview .home-data-card,.financial-overview .asset-summary-hero,.overview-ledger');
  const overviewHeights=await overviewPanels.evaluateAll(items=>items.map(item=>item.getBoundingClientRect().height));
  assert.equal(overviewHeights.length,5);
  assert.ok(overviewHeights.every(height=>height===440),'Overview panels keep equal fixed heights');
  const subscriptionScroll=page.getByRole('region',{name:'订阅与下次扣款列表'});
  assert.ok(await subscriptionScroll.evaluate(element=>element.scrollHeight>element.clientHeight),'Subscription overflow stays inside its panel');
  assert.ok(homeLayout.right.left > homeLayout.left.left);
  assert.ok(Math.abs(homeLayout.right.top - homeLayout.left.top) < 1);
  assert.ok(homeLayout.ledger.top > Math.max(homeLayout.left.bottom,homeLayout.right.bottom));
  assert.ok(Math.abs(homeLayout.ledger.width - (homeLayout.right.right - homeLayout.left.left)) < 1);
  const reportingHelp=page.getByRole('button',{name:'统计口径与说明',exact:true});
  const reportingPanel=page.getByRole('dialog',{name:'统计口径与说明',exact:true});
  const upcoming=page.getByRole('heading',{name:'订阅与下次扣款'});
  await reportingHelp.scrollIntoViewIfNeeded();
  const upcomingOffset=await upcoming.evaluate(element=>element.getBoundingClientRect().top+window.scrollY);
  await reportingHelp.hover();
  assert.equal(await reportingPanel.isVisible(),false);
  await reportingHelp.click();
  await reportingPanel.getByText(billReport.notices[0],{exact:true}).waitFor();
  const panelBounds=await rect(reportingPanel);
  assert.ok(panelBounds.x>=0 && panelBounds.x+panelBounds.width<=width && panelBounds.y>=0 && panelBounds.y+panelBounds.height<=1000);
  assert.equal(await upcoming.evaluate(element=>element.getBoundingClientRect().top+window.scrollY),upcomingOffset);
  await reportingHelp.click();
  await reportingPanel.waitFor({state:'hidden'});
  await reportingHelp.press('Enter');
  await reportingPanel.getByRole('button',{name:'关闭说明'}).click();
  await reportingPanel.waitFor({state:'hidden'});
  assert.equal(await reportingHelp.evaluate(element=>element===document.activeElement),true);
  if(width===1600){
    const bill=page.locator('.home-data-card').filter({has:page.getByRole('heading',{name:'本月支出'})});
    const asset=page.getByRole('region',{name:'银行总资产'});
    const assetValue=asset.locator('.asset-summary-total');
    await asset.getByText('¥5,000.00',{exact:true}).first().waitFor();
    const accountCard=page.locator('.home-data-card').filter({has:page.getByRole('heading',{name:'账户与卡片'})});
    let releaseBill;
    billGate=new Promise(resolve=>{releaseBill=resolve;});
    const billBefore=await rect(bill), subscriptionBefore=await rect(upcoming);
    await bill.getByRole('button',{name:'刷新账单'}).click();
    await bill.getByRole('button',{name:'正在刷新…'}).waitFor();
    assert.equal(await bill.locator('.home-spend-total strong').innerText(),'¥0.00');
    assert.equal((await rect(bill)).height,billBefore.height);
    assert.equal((await rect(upcoming)).y-(await rect(bill)).y,subscriptionBefore.y-billBefore.y);
    spend=2835;releaseBill();
    await bill.getByText('¥28.35',{exact:true}).waitFor();

    billFailure=true;
    await bill.getByRole('button',{name:'刷新账单'}).click();
    await bill.getByRole('alert').filter({hasText:'显示上次结果'}).waitFor();
    assert.equal(await bill.locator('.home-spend-total strong').innerText(),'¥28.35');
    billFailure=false;
    await bill.getByRole('button',{name:'重试账单'}).click();
    await bill.getByRole('alert').waitFor({state:'hidden'});
    await bill.getByRole('button',{name:'刷新账单'}).waitFor();

    let releaseAssets;
    assetGate=new Promise(resolve=>{releaseAssets=resolve;});
    const assetBefore=await rect(asset), accountBefore=await rect(accountCard);
    await asset.getByRole('button',{name:'刷新总资产'}).click();
    await asset.getByRole('button',{name:'正在刷新…'}).waitFor();
    assert.equal(await assetValue.innerText(),'¥5,000.00');
    assert.equal((await rect(asset)).height,assetBefore.height);
    assert.equal((await rect(accountCard)).y-(await rect(asset)).y,accountBefore.y-assetBefore.y);
    assets={...assetSummary,snapshot_id:'updated',total_assets_fen:500100,positions_market_value_fen:100};
    releaseAssets();
    await asset.getByText('¥5,001.00',{exact:true}).waitFor();
  }
  assert.equal(await page.locator('.ledger-table tbody tr').count(),5);
  await page.getByRole('button',{name:'下一页',exact:true}).click();assert.equal(await page.locator('.ledger-table tbody tr').count(),2);
  await page.locator('.bank-sidebar [data-destination="transfer"]').click();
  assert.equal(await page.getByText('即时转账对话',{exact:true}).count(),0);
  assert.equal(await page.getByRole('heading',{name:'转账与收款',exact:true}).count(),1);
  assert.equal(await page.getByText('模拟银行演示',{exact:true}).count(),0);
  const stack=page.locator('.transfer-compose-stack');await stack.locator('.transfer-task').waitFor();
  await page.waitForFunction(()=>!document.querySelector('.nova-mode-changing'));
  assert.deepEqual(await workspaceGeometry(),dockedGeometry);
  const { form, confirmation, accountBounds } = await page.evaluate(() => {
    const bounds = selector => document.querySelector(selector).getBoundingClientRect().toJSON();
    return {form:bounds('.transfer-compose form'),confirmation:bounds('.transfer-task'),accountBounds:bounds('.transfer-accounts')};
  });
  if(width===2560)assert.ok(form.x<accountBounds.x);
  assert.ok(confirmation.y>=form.y+form.height-1);
  assert.ok(confirmation.y-form.y-form.height<=64,JSON.stringify({width,form,confirmation}));
  const tabs=page.getByRole('tablist',{name:'转账与收款'});
  const tabStyle=tab=>tab.evaluate(element=>{
    const style=getComputedStyle(element);
    return [style.minHeight,style.borderRadius,style.fontSize,getComputedStyle(element,'::after').height];
  });
  const transferTabStyle=await tabStyle(tabs.getByRole('tab',{name:'转账',exact:true}));
  await tabs.getByRole('tab',{name:'转账',exact:true}).focus();
  await page.keyboard.press('ArrowRight');
  assert.equal(await tabs.getByRole('tab',{name:'发起收款'}).getAttribute('aria-selected'),'true');
  await page.getByText('＋ 添加联系人',{exact:true}).click();
  assert.equal(await page.locator('form form').count(),0);
  await tabs.getByRole('tab',{name:'收款申请'}).click();
  assert.ok(await page.getByRole('heading',{name:'收款申请'}).isVisible());
  await tabs.getByRole('tab',{name:'转账',exact:true}).click();
  assert.ok(await stack.locator('.transfer-task').isVisible());
  assert.equal(await stack.locator('.transfer-compose .transfer-task').count(),1);
  assert.equal(await page.locator('.transfer-ledger').count(),0);
  const transferForm=page.locator('.transfer-form');
  const recipientType=transferForm.getByRole('group',{name:'收款账户类型'});
  const executionTime=transferForm.getByRole('group',{name:'执行时间'});
  const segmentAppearance=group=>group.evaluate(async element=>{
    await Promise.allSettled(element.getAnimations({subtree:true}).map(animation=>animation.finished));
    const row=element.parentElement;
    const label=row.firstElementChild.getBoundingClientRect();
    const bounds=element.getBoundingClientRect();
    const buttons=Array.from(element.querySelectorAll('button'),button=>({
      pressed:button.getAttribute('aria-pressed'),
      background:getComputedStyle(button).backgroundColor,
      color:getComputedStyle(button).color,
    }));
    return {
      sameLine:Math.abs(label.top+label.height/2-bounds.top-bounds.height/2)<2,
      rightAligned:Math.abs(row.getBoundingClientRect().right-bounds.right)<2,
      border:getComputedStyle(element).borderWidth,
      buttons,
    };
  });
  const timingAppearance=await segmentAppearance(executionTime);
  assert.equal(timingAppearance.sameLine,true);
  assert.equal(timingAppearance.rightAligned,true);
  assert.equal(timingAppearance.border,'1px');
  assert.notEqual(timingAppearance.buttons[0].background,timingAppearance.buttons[1].background);
  assert.deepEqual(await segmentAppearance(recipientType),timingAppearance);
  const phone=recipientType.getByRole('button',{name:'手机号'});
  const cardNumber=recipientType.getByRole('button',{name:'银行卡号'});
  const phoneInput=transferForm.getByRole('textbox',{name:'手机号',exact:true});
  const cardInput=transferForm.getByRole('textbox',{name:'银行卡号',exact:true});
  await phoneInput.fill('13800000002');
  await cardNumber.focus();
  await page.keyboard.press('Enter');
  await cardInput.fill('622200001234');
  await page.mouse.move(0,0);
  assert.deepEqual((await segmentAppearance(recipientType)).buttons,[...timingAppearance.buttons].reverse());
  await phone.click();
  assert.equal(await phoneInput.inputValue(),'13800000002');
  await cardNumber.click();
  assert.equal(await cardInput.inputValue(),'622200001234');
  await cardInput.fill('');
  await phone.click();
  await phoneInput.fill('');
  if (process.env.WORKSPACE_DEV_PREFILL) {
    await page.evaluate(async ({task}) => {
      const {offerManualPrefill} = await import('/src/services/manualPrefill.ts');
      window.dispatchEvent(new CustomEvent('nova-manual-navigate', {detail:{destination:'transfer'}}));
      offerManualPrefill({key:'transfer:draft',draft:{recipient:'接管收款人',phone:'13800000002',payer:'A1',amount:'38.50',note:'接管备注',executionMode:'scheduled',scheduledAt:'2026-12-20T10:00'},task:{}});
    },{task});
    await page.waitForFunction(() => document.activeElement?.id === 'transfer-focus-form');
    assert.equal(await page.getByLabel('金额（元）',{exact:true}).filter({visible:true}).inputValue(),'38.50');
    assert.equal(await page.getByLabel('执行时间（北京时间）').inputValue(),'2026-12-20T10:00');
    await tabs.getByRole('tab',{name:'发起收款'}).click();
    await tabs.getByRole('tab',{name:'转账',exact:true}).click();
    assert.equal(await page.getByLabel('金额（元）',{exact:true}).filter({visible:true}).inputValue(),'38.50');
    await page.evaluate(async task => {
      const {offerManualPrefill} = await import('/src/services/manualPrefill.ts');
      window.dispatchEvent(new CustomEvent('nova-manual-navigate', {detail:{destination:'transfer'}}));
      offerManualPrefill({key:'transfer:review',draft:{},task:{task}});
    },task);
    await page.waitForFunction(() => document.activeElement?.id === 'transfer-focus-task');
    assert.equal(await page.evaluate(() => localStorage.getItem('active-task-LAYOUT')),task.task_id);
    assert.ok(await stack.getByRole('button',{name:'确认转账',exact:true}).isVisible());
  }
  await page.screenshot({path:`.deps/workspace-redesign/transfer-${width}.png`,fullPage:true});
  await page.locator('.bank-sidebar [data-destination="cards"]').click();
  const row=page.locator('.card-list > li').first();await row.getByRole('button',{name:'锁卡',exact:true}).click();
  await row.getByRole('button',{name:'生成确认信息',exact:true}).click();await row.getByText('演示确认',{exact:true}).waitFor();
  assert.equal(await page.locator('.card-management .subscription-confirm').count(),1);
  assert.ok((await rect(page.locator('.card-list > li').nth(1))).y>(await rect(row.locator('.subscription-confirm'))).y);
  await page.screenshot({path:`.deps/workspace-redesign/cards-${width}.png`,fullPage:true});
  await page.locator('.bank-sidebar [data-destination="subscriptions"]').click();
  const sub=page.locator('.subscription-grid > li').first();
  const subscriptionLayout=await page.locator('.subscription-grid > li').evaluateAll(items=>items.map(item=>({top:item.getBoundingClientRect().top+scrollY,height:item.getBoundingClientRect().height})));
  const assertSubscriptionLayout=async()=>assert.deepEqual(await page.locator('.subscription-grid > li').evaluateAll(items=>items.map(item=>({top:item.getBoundingClientRect().top+scrollY,height:item.getBoundingClientRect().height}))),subscriptionLayout);
  let releaseCancellationPreview;
  cancellationPreviewGate=new Promise(resolve=>{releaseCancellationPreview=resolve;});
  await sub.getByRole('button',{name:'取消订阅',exact:true}).click();
  await sub.getByRole('button',{name:'正在核对…',exact:true}).waitFor();
  assert.ok(await sub.getByRole('button',{name:'正在核对…',exact:true}).isDisabled());
  await assertSubscriptionLayout();
  releaseCancellationPreview();
  await sub.getByRole('button',{name:'确认取消',exact:true}).waitFor({state:'visible'});
  await page.waitForFunction(()=>!document.querySelector('.subscription-confirmation-overlay [disabled]'));
  const outer=await rect(sub),overlay=await rect(sub.locator('.subscription-confirmation-overlay'));
  assert.ok(Math.abs(overlay.x-outer.x-1)<0.5 && Math.abs(overlay.width-outer.width+2)<0.5,'Confirmation background fills the card inside its border');
  await assertSubscriptionLayout();
  assert.ok(await sub.locator('.subscription-face').evaluate(el=>el.inert));
  await sub.getByRole('button',{name:'返回',exact:true}).click();
  await assertSubscriptionLayout();
  await sub.getByRole('button',{name:'模拟扣费',exact:true}).click();await sub.getByRole('button',{name:'确认模拟扣费',exact:true}).waitFor();
  assert.equal(await page.locator('.subscription-workspace .subscription-confirm').count(),1);
  await assertSubscriptionLayout();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  if (width === 1600) {
    const nav = section => page.locator('.bank-sidebar [data-destination="' + section + '"]');
    await nav('home').click();
    await page.locator('.overview-shortcuts').getByRole('button',{name:/^发起收款/}).click();
    assert.equal(await tabs.getByRole('tab',{name:'发起收款'}).getAttribute('aria-selected'),'true');
    await page.waitForFunction(()=>document.activeElement?.id==='transfer-focus-collection');
    await tabs.getByRole('tab',{name:'收款申请'}).click();
    const requestRow = page.locator('#payment-requests li').filter({hasText:'测试花店'});
    await requestRow.getByRole('button',{name:'继续付款'}).click();
    await requestRow.getByRole('button',{name:'确认付款',exact:true}).waitFor();
    assert.equal(writes.filter(p=>p.endsWith('/tasks/payment-task/confirm')).length,0);
    await page.reload();
    await nav('transfer').click();
    await requestRow.getByRole('button',{name:'确认付款',exact:true}).waitFor();
    await requestRow.getByRole('button',{name:'确认付款',exact:true}).dblclick();
    await requestRow.getByText('模拟付款已确认',{exact:true}).waitFor();
    assert.equal(writes.filter(p=>p.endsWith('/payment-requests/R1/accept')).length,1);
    assert.equal(writes.filter(p=>p.endsWith('/tasks/payment-task/confirm')).length,1);
    await nav('insights').click();
    const billTabs = page.getByRole('tablist').filter({has:page.getByRole('tab',{name:'账单总览'})});
    const billOverview=billTabs.getByRole('tab',{name:'账单总览'});
    await billOverview.waitFor();
    assert.deepEqual(await workspaceGeometry(),dockedGeometry);
    assert.equal(await billTabs.getByRole('tab').count(),6);
    assert.deepEqual(await tabStyle(billOverview),transferTabStyle);
    await hoverTab(billOverview);
    assert.equal(await billOverview.evaluate(tab=>getComputedStyle(tab).backgroundColor),'rgb(237, 242, 247)');
    const billHelp=page.getByRole('button',{name:'统计口径与数据说明'});
    const billPanel=page.getByRole('dialog',{name:'统计口径与数据说明'});
    assert.equal(await billHelp.evaluate(el=>getComputedStyle(el).backgroundColor),'rgba(0, 0, 0, 0)');
    await billHelp.click();
    await billPanel.getByText(/补录交易后，原账期的统计可能更新/).waitFor();
    assert.equal(await billPanel.locator('.explanation-content').evaluate(el=>el.scrollHeight<=el.clientHeight),true);
    await billPanel.screenshot({path:'.deps/workspace-redesign/bill-method.png'});
    await page.keyboard.press('Escape');
    await billPanel.waitFor({state:'hidden'});
    assert.equal(await billHelp.evaluate(element=>element===document.activeElement),true);
    await page.getByRole('button',{name:'查看含理财申赎的资金流水'}).click();
    await page.waitForFunction(()=>document.activeElement?.id==='overview-ledger');
    const scrollbar=page.locator('.workspace-scrollbar-thumb');
    await scrollbar.waitFor();
    assert.equal(await scrollbar.evaluate(node=>getComputedStyle(node.parentElement).backgroundColor),'rgba(0, 0, 0, 0)');
    await page.evaluate(()=>window.scrollTo(0,0));
    const thumb=await rect(scrollbar);
    await page.mouse.move(thumb.x+thumb.width/2,thumb.y+Math.min(25,thumb.height/2));
    await page.mouse.down();
    await page.mouse.move(thumb.x+thumb.width/2,thumb.y+Math.min(100,thumb.height/2+50));
    await page.mouse.up();
    assert.ok(await page.evaluate(()=>scrollY>0));
    await nav('insights').click();
    await billOverview.waitFor();
    await billOverview.press('ArrowRight');
    assert.equal(await billTabs.getByRole('tab',{name:'交易明细'}).getAttribute('aria-selected'),'true');
    await billTabs.getByRole('tab',{name:'异常与订阅核对'}).click();
    await page.getByText('待核对样例',{exact:true}).waitFor();
    const reviewed=page.getByRole('button',{name:'已核对（1）'});
    await reviewed.click();
    await page.getByText('已核对样例',{exact:true}).waitFor();
    assert.equal(await page.getByText('待核对样例',{exact:true}).isVisible(),false);
    assert.equal(await reviewed.getAttribute('aria-pressed'),'true');
    await page.mouse.move(5,5);
    await reviewed.evaluate(async element=>{
      await new Promise(requestAnimationFrame);
      await Promise.allSettled(element.getAnimations().map(animation=>animation.finished));
    });
    assert.equal(await reviewed.evaluate(el=>getComputedStyle(el).backgroundColor),'rgb(173, 73, 13)');
    await page.getByRole('button',{name:'待核对（1）'}).click();
    await page.getByText('待核对样例',{exact:true}).waitFor();
    await page.locator('#bill-feature-anomalies').screenshot({path:'.deps/workspace-redesign/bill-review.png'});
    if(process.env.WORKSPACE_DEV_PREFILL){
      await page.evaluate(async action=>{
        const {offerManualPrefill}=await import('/src/services/manualPrefill.ts');
        window.dispatchEvent(new CustomEvent('nova-manual-navigate',{detail:{destination:'insights'}}));
        offerManualPrefill({key:'bill:'+action.action_id,draft:{},task:action});
      },billAction);
      await page.waitForFunction(()=>document.activeElement?.id==='bill-manual-review');
      assert.equal(await billTabs.getByRole('tab',{name:'预算管理'}).getAttribute('aria-selected'),'true');
      assert.equal(writes.filter(path=>path.endsWith('/bill-actions/BILL-HANDOFF/decision')).length,0);
      const review=page.locator('#bill-manual-review');
      await review.getByRole('button',{name:'确认保存'}).click();
      await review.getByText('已确认保存',{exact:true}).waitFor();
      assert.equal(writes.filter(path=>path.endsWith('/bill-actions/BILL-HANDOFF/decision')).length,1);
    }
    await nav('services').click();
    await page.getByRole('tab',{name:'日历',exact:true}).click();
    await page.getByRole('button',{name:'导入 .ics'}).waitFor();
    const agenda=page.locator('.calendar-agenda');
    const fixtureDay=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',dateStyle:'short'})
      .format(new Date(calendarItems[0].starts_at));
    await agenda.getByLabel('选择日历日期').fill(fixtureDay);
    await agenda.getByRole('heading',{name:'已加载日程'}).waitFor();
    const agendaHeight=(await rect(agenda)).height;
    await page.getByRole('button',{name:/添加事件/}).click();
    const calendarForm=page.getByRole('dialog',{name:'添加事件'});
    await calendarForm.getByLabel('事件名称').fill('新增日程样例');
    let releaseCalendar;
    calendarGate=new Promise(resolve=>{releaseCalendar=resolve;});
    await calendarForm.getByRole('button',{name:'保存事件'}).click();
    await agenda.getByText('正在更新…',{exact:true}).waitFor();
    assert.ok(await agenda.getByRole('heading',{name:'已加载日程'}).isVisible());
    assert.equal((await rect(agenda)).height,agendaHeight);
    releaseCalendar();
    await agenda.getByRole('heading',{name:'新增日程样例'}).waitFor();
    await page.getByRole('tab',{name:'蛋糕店',exact:true}).click();
    await page.getByRole('heading',{name:'我的蛋糕订单'}).waitFor();
    assert.deepEqual(await workspaceGeometry(),dockedGeometry);
    assert.equal(await page.getByRole('button',{name:'返回银行',exact:true}).count(),0);
    await page.getByRole('button',{name:'前往付款',exact:true}).click();
    await page.waitForFunction(()=>document.activeElement?.id==='payment-request-R1');
    assert.equal(await tabs.getByRole('tab',{name:'收款申请'}).getAttribute('aria-selected'),'true');
    await nav('scheduled').click();
    await page.getByText('已完成（1）',{exact:true}).click();
    await page.getByText('已完成任务样例',{exact:true}).waitFor();
    await page.getByText('新增自定义任务',{exact:true}).click();
    await page.getByLabel('任务描述').waitFor();
    await page.getByRole('button',{name:'定时转账',exact:true}).click();
    await page.getByLabel('执行时间（北京时间）').waitFor();
    await page.waitForFunction(()=>document.activeElement?.id==='transfer-focus-scheduled');
    await nav('audit').click();
    const auditTable=page.locator('.audit-table-wrap');
    await auditTable.waitFor();
    await page.getByText('筛选记录',{exact:true}).click();
    await page.getByLabel('开始日期（北京时间）').waitFor();
    let releaseAudit;
    auditGate=new Promise(resolve=>{releaseAudit=resolve;});
    const auditHeight=(await rect(auditTable)).height;
    await page.getByRole('button',{name:'查询记录'}).click();
    await page.locator('.audit-refresh-status').getByText('正在更新…').waitFor();
    assert.equal((await rect(auditTable)).height,auditHeight);
    releaseAudit();
    await page.locator('.audit-table-wrap').getByRole('button',{name:/查看.*链路/}).click();
    await page.locator('.audit-detail-row').getByRole('heading',{name:'决策与执行链路'}).waitFor();
    await nav('wealth').click();
    const compact=page.locator('.asset-summary-compact');
    await compact.getByRole('button',{name:'本人风险评估'}).waitFor();
    const metrics=await compact.locator('.asset-summary-metrics > div').evaluateAll(nodes=>nodes.map(node=>node.getBoundingClientRect().toJSON()));
    assert.equal(metrics.length,3);
    assert.ok(metrics[1].top>metrics[0].top && metrics[2].top>metrics[1].top);
    assert.deepEqual(await workspaceGeometry(),dockedGeometry);
    const riskRules=page.getByRole('button',{name:'产品风险与交易规则'});
    assert.equal(await page.locator('.wealth-tabs-row').getByRole('button',{name:'产品风险与交易规则'}).count(),1);
    await page.screenshot({path:'.deps/workspace-redesign/wealth-compact-1600.png'});
    await riskRules.click();
    const riskRulesPopover=page.getByRole('dialog',{name:'产品风险与交易规则'});
    await riskRulesPopover.getByText(/成交后不可撤回/).waitFor();
    await riskRulesPopover.getByRole('button',{name:'关闭说明'}).click();
    const riskEntry=page.getByRole('button',{name:'本人风险评估'});
    const riskDialog=page.getByRole('dialog',{name:'本人风险评估'});
    await riskEntry.click();
    const consent=riskDialog.getByRole('checkbox');
    const consentText=riskDialog.getByText('我已成年并具有完全民事行为能力，以上由本人作答。');
    const checkbox=await rect(consent), label=await rect(consentText);
    assert.ok(checkbox.x< label.x && Math.abs(checkbox.y-label.y)<8);
    await riskDialog.screenshot({path:'.deps/workspace-redesign/risk-assessment.png'});
    const submitRisk=riskDialog.getByRole('button',{name:'提交本人答案'});
    assert.equal(await submitRisk.isEnabled(),false);
    await riskDialog.getByRole('combobox').first().selectOption('0');
    await page.keyboard.press('Escape');
    await riskDialog.waitFor({state:'hidden'});
    assert.equal(await riskEntry.evaluate(el=>el===document.activeElement),true);
    await riskEntry.click();
    assert.equal(await riskDialog.getByRole('combobox').first().inputValue(),'0');
    for(const select of await riskDialog.getByRole('combobox').all())await select.selectOption('0');
    await consentText.click();
    assert.equal(await consent.isChecked(),true);
    await submitRisk.click();
    await riskDialog.getByText('风险承受能力 R3 · 待确认',{exact:true}).waitFor();
    await riskDialog.getByRole('button',{name:'确认评估结果',exact:true}).click();
    await riskDialog.getByText('风险承受能力 R3 · 已确认',{exact:true}).waitFor();
    assert.equal(writes.filter(p=>p.endsWith('/wealth/assessments')).length,1);
    assert.equal(writes.filter(p=>p.endsWith('/wealth/assessments/assessment-fixture/confirm')).length,1);
    const closeRisk=riskDialog.getByRole('button',{name:'关闭风险评估'});
    assert.equal(await closeRisk.innerText(),'×');
    await page.keyboard.press('Escape');
    await riskDialog.waitFor({state:'hidden'});
    for(const name of ['理财规划','目标产品推荐','持仓与收益','产品查询与比较']){
      const tab=page.getByRole('tab',{name,exact:true});
      const contrast=await hoverContrast(tab);
      assert.ok(contrast>=4.5,name+' hover contrast '+contrast.toFixed(2));
    }
    const planTab=page.getByRole('tab',{name:'理财规划',exact:true});
    await planTab.focus();
    await planTab.press('ArrowRight');
    assert.equal(await page.getByRole('tab',{name:'目标产品推荐',exact:true}).getAttribute('aria-selected'),'true');
    await page.getByRole('button',{name:'匹配产品',exact:true}).waitFor();
    await planTab.click();
    await page.getByRole('button',{name:'生成理财规划',exact:true}).waitFor();
    await page.getByRole('tab',{name:'持仓与收益'}).click();
    await page.getByRole('button',{name:'查询我的持仓',exact:true}).click();
    const redeem=page.getByRole('row').filter({hasText:fund.name}).getByRole('button',{name:'赎回',exact:true});
    const redemptionDialog=page.getByRole('dialog',{name:'持仓赎回输入'});
    for(const [mode,value] of redemptionInputs){
      await redeem.click();
      await redemptionDialog.getByText(/成交后资金即时到账/).waitFor();
      const method=redemptionDialog.getByRole('group',{name:'输入方式',exact:true});
      const radios=method.getByRole('radio');
      assert.equal(await radios.count(),3);
      assert.equal(await radios.first().isChecked(),true);
      assert.equal(await redemptionDialog.getByRole('combobox').count(),0);
      const input=redemptionDialog.getByRole('textbox');
      if(mode==='market_value'){
        const [first,second]=await Promise.all([rect(radios.nth(0)),rect(radios.nth(1))]);
        assert.ok(second.x>first.x+first.width && Math.abs(first.y-second.y)<2);
        await input.fill('500');
        await radios.first().focus();
        await page.keyboard.press('ArrowRight');
        assert.equal(await radios.nth(1).isChecked(),true);
        assert.equal(await input.inputValue(),'');
        await page.keyboard.press('Tab');
        assert.equal(await input.evaluate(el=>el===document.activeElement),true);
      }
      await method.locator(`input[value="${mode}"]`).check();
      await input.fill(value);
      await redemptionDialog.getByRole('button',{name:'统一核对1只赎回'}).click();
      await redemptionDialog.getByRole('heading',{name:'核对全部赎回'}).waitFor();
      await redemptionDialog.getByRole('button',{name:'关闭赎回窗口'}).click();
    }
    assert.equal(writes.filter(p=>p.endsWith('/wealth/redemptions/prepare')).length,redemptionInputs.length);
    await page.getByRole('checkbox',{name:'勾选本页持仓',exact:true}).check();
    await page.getByRole('button',{name:'赎回已选持仓',exact:true}).click();
    const methods=redemptionDialog.getByRole('group',{name:'输入方式',exact:true});
    assert.equal(await methods.count(),2);
    await methods.first().getByRole('radio',{name:'按持仓比例（%）'}).check();
    assert.equal(await methods.last().getByRole('radio',{name:'按份额',exact:true}).isChecked(),true);
    await redemptionDialog.getByRole('button',{name:'关闭赎回窗口'}).click();
    const rateHelp=page.getByRole('button',{name:'收益率口径说明'});
    const rateTooltip=page.getByRole('tooltip').filter({hasText:'非年化收益率'});
    await rateHelp.waitFor();
    assert.equal(await rateTooltip.isVisible(),false);
    await rateHelp.hover();
    await rateTooltip.waitFor();
    const rate=await rect(page.locator('.returns-rate-label + dd'));
    const tooltip=await rect(rateTooltip), icon=await rect(rateHelp);
    assert.ok(tooltip.x>icon.x+icon.width && tooltip.y+tooltip.height<=rate.y,
      JSON.stringify({rate,tooltip,icon}));
    await rateTooltip.hover();
    assert.equal(await rateTooltip.isVisible(),true);
    await page.keyboard.press('Escape');
    await rateTooltip.waitFor({state:'hidden'});
    await page.mouse.move(0,0);
    await rateHelp.focus();
    await rateTooltip.waitFor();
    await page.keyboard.press('Tab');
    await rateTooltip.waitFor({state:'hidden'});
    let releaseReturns;
    returnsGate=new Promise(resolve=>{releaseReturns=resolve;});
    const returnsSection=page.getByRole('region',{name:'整体理财表现'});
    const returnsHeight=(await rect(returnsSection)).height;
    const statistics=returnsSection.getByRole('tablist',{name:'收益统计'});
    assert.equal(await statistics.getByRole('tab').count(),4);
    assert.ok(await statistics.getByRole('tab',{name:'昨日收益'}).getAttribute('aria-selected')==='true');
    await statistics.getByRole('tab',{name:'累计收益'}).click();
    await returnsSection.getByText('正在更新收益…').waitFor();
    assert.ok(await returnsSection.getByText('区间收益',{exact:true}).isVisible());
    assert.equal((await rect(returnsSection)).height,returnsHeight);
    releaseReturns();
    await returnsSection.locator('.returns-summary dt').filter({hasText:'累计收益'}).waitFor();
    await page.getByRole('tab',{name:'目标产品推荐'}).click();
    const matchMethod=page.getByRole('combobox',{name:'匹配方式',exact:true});
    const methodBounds=await rect(matchMethod);
    const categoryBounds=await rect(page.getByRole('combobox',{name:'产品类别',exact:true}));
    assert.ok(categoryBounds.x>methodBounds.x+methodBounds.width && categoryBounds.y===methodBounds.y);
    await matchMethod.selectOption('name');
    const nameField=await rect(page.getByRole('textbox',{name:'推荐产品名称或代码',exact:true}));
    assert.equal(nameField.y,methodBounds.y);
    await matchMethod.selectOption('category');
    await page.getByRole('button',{name:'匹配产品',exact:true}).click();
    const candidate=page.locator('.picker-card').filter({hasText:fund.name});
    const productName=candidate.locator('.picker-check');
    const detailsButton=candidate.getByRole('button',{name:`查看${fund.name}详情`});
    await detailsButton.waitFor();
    const nameBounds=await rect(productName), buttonBounds=await rect(detailsButton);
    assert.ok(buttonBounds.x>nameBounds.x+nameBounds.width && Math.abs(buttonBounds.y+buttonBounds.height/2-nameBounds.y-nameBounds.height/2)<2);
    await detailsButton.click();
    const detail=page.getByRole('dialog',{name:'产品详情',exact:true});
    await detail.getByRole('heading',{name:fund.name}).waitFor();
    await detail.getByText('成交后即时到账',{exact:true}).waitFor();
    const fees=detail.locator('.wealth-detail-fees');
    const feeBounds=await Promise.all(['申购费率 0%','销售服务费率 0%','赎回费率 0%'].map(name=>rect(fees.getByText(name,{exact:true}))));
    assert.ok(feeBounds.every(bounds=>bounds.y===feeBounds[0].y));
    const sharpe=detail.locator('.wealth-metric-grid article').filter({hasText:'近一年夏普比率'});
    for(const [period,change] of [['近一月','1.00%'],['近三月','3.00%'],['近一年','8.00%']]){
      await detail.getByRole('button',{name:period,exact:true}).click();
      assert.equal(await sharpe.locator('p').innerText(),'-0.25');
      assert.equal(await detail.getByText(change,{exact:true}).count(),1);
    }
    const metricHelp=detail.getByRole('button',{name:'净值涨跌幅说明'});
    const metricTip=detail.getByRole('tooltip').filter({hasText:'未计现金分红'});
    await metricHelp.hover();
    await metricTip.waitFor();
    assert.equal(await detail.getByRole('dialog').count(),0);
    await page.keyboard.press('Escape');
    await metricTip.waitFor({state:'hidden'});
    assert.ok(await detail.isVisible());
    assert.doesNotMatch(await detail.innerText(),/行情存档|切换走势区间时保持固定/);
    await page.screenshot({path:'.deps/workspace-redesign/wealth-product-detail.png'});
    await detail.getByRole('button',{name:'关闭',exact:true}).click();
    assert.equal(await candidate.getByRole('checkbox').isChecked(),false);
    assert.equal(writes.filter(p=>p.endsWith('/wealth/actions')).length,3);

    await page.getByRole('tab',{name:'产品查询与比较'}).click();
    await page.getByRole('button',{name:'比较产品',exact:true}).waitFor();
    await page.getByLabel('产品',{exact:true}).selectOption(tieredFund.product_id);
    await page.getByRole('button',{name:'查看产品详情',exact:true}).click();
    await detail.getByRole('heading',{name:tieredFund.name}).waitFor();
    await detail.getByRole('link',{name:/原始说明书/}).waitFor();
    const tiers=detail.getByText('赎回费率按持有期计费',{exact:true});
    await tiers.click();
    await detail.getByText('持有不满 7 天 · 1.5%',{exact:true}).waitFor();
    await detail.getByText('持有满 7 天 · 0%',{exact:true}).waitFor();
    await page.keyboard.press('Escape');
    await detail.waitFor({state:'hidden'});
    if(process.env.WORKSPACE_DEV_PREFILL) {
      await page.evaluate(async () => {
        const {offerManualPrefill} = await import('/src/services/manualPrefill.ts');
        offerManualPrefill({key:'wealth:recommend-fixture',draft:{},task:{context_id:'ctx',command:{kind:'recommend'}}});
      });
      await page.getByRole('button',{name:'匹配产品',exact:true}).waitFor();
      assert.equal(await page.getByRole('tab',{name:'目标产品推荐'}).getAttribute('aria-selected'),'true');
      await page.evaluate(async () => {
        const {offerManualPrefill} = await import('/src/services/manualPrefill.ts');
        window.dispatchEvent(new CustomEvent('nova-manual-navigate',{detail:{destination:'wealth'}}));
        offerManualPrefill({key:'wealth:fixture',draft:{},task:{context_id:'ctx',execution_plan_id:'fixture-original',command:{kind:'purchase'}}});
      });
      await page.getByText('原方案已完成',{exact:true}).waitFor();
    }
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await page.getByRole('button',{name:'更多示例'}).click();
    const examples=page.locator('#nova-help');
    await examples.waitFor();
    assert.doesNotMatch(await examples.innerText(),/账户资金与交易均为模拟|申购和赎回各自独立确认/);
    const microphone=page.getByRole('button',{name:'开始语音输入',exact:true});
    assert.ok(await hoverContrast(microphone)>=4.5,'idle microphone hover contrast');
    await microphone.click();
    const recording=page.getByRole('button',{name:'结束录音',exact:true});
    assert.ok(await hoverContrast(recording)>=4.5,'recording microphone hover contrast');
    await page.getByText(/正在录音 [1-9]/).waitFor();
    await recording.click();
    const voiceNotice=page.locator('.nova-voice-notice').filter({hasText:'已填入转写文字'});
    await voiceNotice.waitFor();
    const composer=page.getByRole('textbox',{name:'向 NOVA 提问'});
    const noticeBounds=await rect(voiceNotice), inputBounds=await rect(composer);
    const paneBounds=await rect(page.locator('#nova-panel')), exampleBounds=await rect(examples);
    assert.ok(noticeBounds.x>=paneBounds.x && noticeBounds.x+noticeBounds.width<=paneBounds.x+paneBounds.width);
    assert.ok(noticeBounds.y>=inputBounds.y+inputBounds.height && noticeBounds.y>=exampleBounds.y+exampleBounds.height);
    await voiceNotice.waitFor({state:'hidden',timeout:6500});
    assert.equal(await composer.inputValue(),'看看我的账户余额');
    assert.equal(writes.filter(p=>p.endsWith('/voice/transcriptions')).length,1);
    voiceReady=false;
    await page.reload();
    const retryVoice=page.getByRole('button',{name:'重试语音服务',exact:true});
    assert.ok(await hoverContrast(retryVoice)>=4.5,'retry voice hover contrast');
    await page.evaluate(()=>{
      localStorage.removeItem('active-task-LAYOUT');
      localStorage.removeItem('active-payment-request-LAYOUT');
      localStorage.setItem('transfer-session-LAYOUT','legacy-fixture');
    });
    const legacySnapshot=page.waitForResponse(response=>response.url().endsWith('/tasks/conversations/legacy-fixture'));
    await page.reload();
    await legacySnapshot;
    await nav('transfer').click();
    await page.getByText('旧会话中的原转账任务',{exact:true}).waitFor();
    await page.getByRole('button',{name:'修改或清空备注'}).waitFor();
    await page.getByRole('button',{name:'确认转账',exact:true}).waitFor();
    assert.equal(writes.some(p=>p.endsWith('/tasks/messages')||p.endsWith('/tasks/transfers')),false);

    const novaSession={session_id:'redemption-chat',title:'赎回布局验证',created_at:'2026-11-19T00:00:00Z',updated_at:'2026-11-19T00:00:00Z'};
    const novaRedemption={
      task_id:'redemption-chat-task',version:1,nova_session_id:novaSession.session_id,request_id:'redemption-chat-request',
      context_id:'ctx',closed:false,command:{kind:'redeem',products:[{product_id:fund.product_id,product_version:fund.version}],
        amounts_yuan:[],redemption_input:'units',redemption_value:'5.0001',period:'month'},
      form:{positions_page:{table_data:{object_type:'positions',scope_key:'fixture',rows:[position,secondPosition]},snapshot_id:'layout-holdings'}},
      view_context:{completed_stages:['holdings'],selected_products:[{position_key:position.position_key}],redemption_inputs:{[position.position_key]:{mode:'units',value:'5.0001',redemption:'quick'}}},
    };
    let activeWealthCard=novaRedemption;
    const novaTransfer={
      chat_task_id:'timing-chat-task',origin_request_id:'timing-chat-request',status:'COLLECTING',
      recipient:'测试收款人',missing_fields:['收款账号'],candidates:[],
      card:{card_id:'timing-chat-task',card_type:'transfer',version:1,status:'DRAFT',editable:true,cancellable:true,agent_released:false,
        fields:{recipient:'测试收款人',amount_fen:1500,payer_account_id:'A1',note:'测试',execution_mode:'instant'},
        options:{candidates:[],payer_accounts:[{option_id:'A1',label:'演示账户',available_fen:500000}]},missing_fields:['收款账号'],bank_plan:null},
      form:{recipient:'测试收款人',amount_yuan:'15.00',payer_account_id:'A1',note:'测试',
        execution_mode:'instant',clear_phone:false,clear_card:false},
    };
    const emptySession={...novaSession,session_id:'empty-chat',title:'空白对话'};
    await page.route('**/bank/nova/conversations',route=>route.fulfill({
      json:route.request().method()==='POST'?emptySession:[novaSession],
    }));
    const tail='这条是最后一条消息。';
    const longReply='这是滚动测试中的历史消息。\n\n'.repeat(58)+tail;
    await page.route('**/bank/nova/conversations/redemption-chat',route=>route.fulfill({json:{...novaSession,
      messages:[{role:'assistant',content:'请查看理财任务。',request_id:activeWealthCard.request_id},
        {role:'assistant',content:'请核对转账草稿。',request_id:novaTransfer.origin_request_id},
        {role:'assistant',content:longReply,request_id:'long-reply'}],
    }}));
    await page.route('**/nova/wealth-sessions/redemption-chat',route=>route.fulfill({json:[activeWealthCard]}));
    await page.route('**/nova/task-sessions/redemption-chat',route=>route.fulfill({json:{
      session_id:novaSession.session_id,session_version:1,transfer_tasks:[novaTransfer],collection_cards:[],
    }}));
    await page.route('**/nova/execution-queues/redemption-chat',route=>route.fulfill({json:null}));
    await page.route('**/nova/presentation/redemption-chat',route=>route.fulfill({json:[
      {key:`wealth:${activeWealthCard.task_id}`,label:'理财任务',request_id:activeWealthCard.request_id},
      {key:`transfer:${novaTransfer.chat_task_id}`,label:'转账',request_id:novaTransfer.origin_request_id},
    ]}));
    await page.route('**/nova/task-sessions/redemption-chat/cards/*/*/changes',async route=>{
      const {changes,card_version}=route.request().postDataJSON();
      assert.equal(card_version,activeWealthCard.version);
      if(changes.period) activeWealthCard={...activeWealthCard,version:activeWealthCard.version+1,
        command:{...activeWealthCard.command,period:changes.period}};
      if(changes.holdings?.length){
        const input=changes.holdings[0];
        const key=input.position_key;
        const view=activeWealthCard.view_context;
        activeWealthCard={...activeWealthCard,version:activeWealthCard.version+1,view_context:{...view,
          redemption_inputs:{...view.redemption_inputs,[key]:{mode:input.input_mode,value:input.value??'',redemption:input.redemption_mode}}}};
      }
      return route.fulfill({json:{wealth_cards:[activeWealthCard]}});
    });
    const linkedPlans=[];
    await page.route('**/nova/wealth-sessions/redemption-chat/cards/redemption-chat-task',route=>{
      linkedPlans.push(route.request().postDataJSON().execution_plan_id);
      return route.fulfill({json:[novaRedemption]});
    });
    await page.route('**/nova/wealth-sessions/redemption-chat/cards/redemption-chat-task/view',route=>route.fulfill({json:{}}));
    await page.reload();
    const inlineRedemption=page.locator('.nova-wealth-card').getByRole('region',{name:'持仓赎回输入'});
    const inlineMethods=inlineRedemption.getByRole('radio');
    const inlineQuantity=inlineRedemption.getByRole('textbox',{name:`${position.position_key}赎回输入`});
    await inlineMethods.first().waitFor();
    assert.deepEqual(await inlineMethods.evaluateAll(radios=>radios.map(radio=>radio.value)),redemptionInputs.map(([mode])=>mode));
    assert.equal(await inlineQuantity.inputValue(),'5.0001');
    const radioTextGap=await inlineMethods.first().evaluate(radio=>{
      const box=radio.getBoundingClientRect();
      const text=radio.parentElement.querySelector('span').getBoundingClientRect();
      return {centerDelta:Math.abs(box.top+box.height/2-text.top-text.height/2),gap:text.left-box.right};
    });
    assert.ok(radioTextGap.centerDelta<=2 && radioTextGap.gap>=5,JSON.stringify(radioTextGap));
    await inlineRedemption.getByRole('radio',{name:'按持仓比例（%）',exact:true}).check();
    assert.equal(await inlineQuantity.inputValue(),'');
    await inlineQuantity.fill(redemptionInputs[2][1]);
    const preparedRequest=page.waitForRequest('**/wealth/redemptions/prepare');
    await inlineRedemption.getByRole('button',{name:'统一核对1只赎回'}).click();
    assert.equal((await preparedRequest).headers()['x-nova-wealth-task'],novaRedemption.task_id);
    await inlineRedemption.getByRole('heading',{name:'核对全部赎回'}).waitFor();
    assert.deepEqual(linkedPlans,['layout-redemption']);

    const timing=page.locator('.nova-transfer-card').getByRole('group',{name:'执行时间'});
    const date=page.locator('.nova-transfer-card').getByLabel('执行时间（北京时间）');
    await timing.getByRole('button',{name:'定时',exact:true}).click();
    await date.fill('2099-12-30T09:15');
    await timing.getByRole('button',{name:'立即',exact:true}).click();
    await date.waitFor({state:'hidden'});
    await timing.getByRole('button',{name:'定时',exact:true}).click();
    assert.equal(await date.inputValue(),'2099-12-30T09:15');

    const multiCard={entry_id:'batch-draft',origin_request_id:'card-turn',kind:'card',
      title:'银行卡综合操作',action:'card_batch_update',card_id:cards[0].card_id,bank_card:cards[0],
      card:{card_id:'batch-draft',card_type:'card_operation',version:3,status:'DRAFT',editable:true,cancellable:true,agent_released:false,
        fields:{card_id:cards[0].card_id,card_label:'演示借记卡',tab:null,status_action:null},
        options:{tabs:[],status_actions:[]},missing_fields:[],pending_changes:['调整单笔限额','关闭境外渠道'],blocking:null,operation:null}};
    await page.route('**/bank/nova/conversations/redemption-chat',route=>route.fulfill({json:{...novaSession,
      messages:[{role:'assistant',content:'请核对卡片设置。',request_id:'card-turn'}],
    }}));
    const cardMeta={key:'card:batch-draft',id:'batch-draft',label:'银行卡综合操作',type:'card',
      destination:'cards',request_id:'card-turn',finished:false};
    await page.route('**/nova/task-sessions/redemption-chat',route=>route.fulfill({json:{
      session_id:novaSession.session_id,session_version:1,transfer_tasks:[],collection_cards:[],card_operations:[multiCard],
    }}));
    await page.route('**/nova/presentation/redemption-chat',route=>route.fulfill({json:[cardMeta]}));
    const released=[];
    await page.route('**/nova/presentation/redemption-chat/release',route=>{
      released.push(route.request().postDataJSON());
      return route.fulfill({json:{message:'已人工接管'}});
    });
    await page.reload();
    await page.locator('[data-nova-task="card:batch-draft"]').getByText('关闭境外渠道').waitFor();
    const beforeRelease=writes.length;
    assert.equal(await toggle.getAttribute('aria-expanded'),'true');
    await page.getByRole('button',{name:'人工接管',exact:true}).click();
    await page.locator('.nova-mode-changing').waitFor();
    const targetRow=page.locator('.card-list > li').filter({hasText:cards[0].card_number});
    const pendingEdits=targetRow.getByLabel('待办修改');
    await pendingEdits.getByText('调整单笔限额').waitFor();
    await pendingEdits.getByText('关闭境外渠道').waitFor();
    await page.locator('.nova-mode-changing').waitFor({state:'detached'});
    assert.equal(await toggle.getAttribute('aria-expanded'),'false');
    assert.deepEqual(released.map(({key,mode})=>[key,mode]),[['card:batch-draft','manual']]);
    assert.equal(writes.slice(beforeRelease).filter(path=>path.includes('/cards/')||path.includes('/operations/')).length,0);
    await page.unroute('**/bank/nova/conversations/redemption-chat');
    await page.unroute('**/nova/task-sessions/redemption-chat');
    await page.unroute('**/nova/presentation/redemption-chat');
    await page.route('**/bank/nova/conversations/redemption-chat',route=>route.fulfill({json:{...novaSession,
      messages:[{role:'assistant',content:'请查看理财任务。',request_id:activeWealthCard.request_id},
        {role:'assistant',content:'请核对转账草稿。',request_id:novaTransfer.origin_request_id},
        {role:'assistant',content:longReply,request_id:'long-reply'}],
    }}));
    await page.route('**/nova/task-sessions/redemption-chat',route=>route.fulfill({json:{
      session_id:novaSession.session_id,session_version:1,transfer_tasks:[novaTransfer],collection_cards:[],
    }}));
    await page.route('**/nova/presentation/redemption-chat',route=>route.fulfill({json:[
      {key:'wealth:'+activeWealthCard.task_id,label:'理财任务',request_id:activeWealthCard.request_id},
      {key:'transfer:'+novaTransfer.chat_task_id,label:'转账',request_id:novaTransfer.origin_request_id},
    ]}));
    activeWealthCard=novaRedemption;
    const wealthOnlySession={session_id:novaSession.session_id,session_version:1,transfer_tasks:[],collection_cards:[]};
    const wealthOnlyRoute=route=>route.fulfill({json:wealthOnlySession});
    await page.route('**/nova/task-sessions/redemption-chat',wealthOnlyRoute);
    await page.reload();
    await inlineQuantity.waitFor();
    const beforeHandoff=writes.length;
    await page.getByRole('button',{name:'人工接管',exact:true}).click();
    const continued=page.getByRole('region',{name:'继续原理财任务'});
    const continuedQuantity=continued.getByRole('textbox',{name:position.position_key+'赎回输入'});
    await continuedQuantity.waitFor();
    assert.equal(await continuedQuantity.inputValue(),'5.0001');
    assert.equal(await page.getByRole('tab',{name:'持仓与收益'}).getAttribute('aria-selected'),'true');
    assert.deepEqual(released.at(-1)?.key,'wealth:'+novaRedemption.task_id);
    assert.equal(writes.slice(beforeHandoff).filter(path=>path.includes('/wealth/redemptions/')).length,0);
    await page.unroute('**/nova/task-sessions/redemption-chat',wealthOnlyRoute);
    activeWealthCard={...novaRedemption,command:{...novaRedemption.command,kind:'returns',period:'year',products:[]}};
    await page.reload();
    const returnsCard=page.locator(`[data-nova-task="wealth:${activeWealthCard.task_id}"]`);
    await returnsCard.getByRole('button',{name:'展开',exact:true}).click();
    const novaStatistics=page.locator('.nova-wealth-card').getByRole('tablist',{name:'收益统计'});
    const yearOption=novaStatistics.getByRole('tab',{name:'近一年收益'});
    await yearOption.waitFor();
    assert.ok(await yearOption.getAttribute('aria-selected')==='true');
    const query=page.waitForRequest(request=>new URL(request.url()).pathname.endsWith('/wealth/returns')
      &&new URL(request.url()).searchParams.get('period')==='cumulative');
    await yearOption.press('ArrowRight');
    await query;
    assert.ok(await novaStatistics.getByRole('tab',{name:'累计收益'}).getAttribute('aria-selected')==='true');

    const novaPanel=page.locator('#nova-panel');
    for(const expanded of [false,true]){
      if(await toggle.getAttribute('aria-expanded')!==String(expanded))await toggle.click();
      await page.waitForFunction(expected=>{
        const workspace=document.querySelector('.home-workspace');
        return workspace.classList.contains('nova-expanded')===expected&&!workspace.classList.contains('nova-mode-changing');
      },expanded);
      for(const selector of ['.nova-transfer-card','.nova-wealth-card']){
        const frame=await novaPanel.locator(selector).evaluate(card=>{
          const inner=getComputedStyle(card), outer=getComputedStyle(card.closest('.nova-task-surface'));
          return {border:inner.borderLeftWidth,shadow:inner.boxShadow,outerBorder:outer.borderLeftWidth,
            inset:Number.parseFloat(outer.paddingLeft)};
        });
        assert.equal(frame.border,'0px');
        assert.equal(frame.shadow,'none');
        assert.equal(frame.outerBorder,'1px');
        assert.ok(frame.inset>=16,'The task surface provides a consistent inset');
      }
      assert.equal(await novaPanel.locator('.nova-help-toggle,.nova-home-suggestions,.nova-quick-prompts').count(),0);
      const layout=await novaPanel.evaluate((panel,lastLine)=>{
        const viewport=panel.querySelector('.agent-body');
        const composer=panel.querySelector('.agent-compose');
        const lastParagraph=[...panel.querySelectorAll('.nova-markdown p')].find(p=>p.textContent===lastLine);
        const {left,right,top,bottom}=composer.getBoundingClientRect();
        viewport.scrollTop=viewport.scrollHeight-viewport.clientHeight;
        const lastAtEnd=lastParagraph.getBoundingClientRect().bottom;
        viewport.scrollTop-=top-lastAtEnd+20;
        return {
          bodyEnd:viewport.getBoundingClientRect().bottom,
          composerEnd:bottom,composerTop:top,lastAtEnd,
          lastDuringScroll:lastParagraph.getBoundingClientRect().bottom,
          composerAbove:composer.contains(document.elementFromPoint((left+right)/2,top+18)),
        };
      },tail);
      assert.ok(layout.bodyEnd>layout.composerEnd && layout.bodyEnd-layout.composerEnd<=25,
        'The conversation reaches under the composer with a single bottom inset');
      assert.ok(layout.lastAtEnd<layout.composerTop-4,'The last message can scroll above the composer');
      assert.ok(layout.lastDuringScroll>layout.composerTop && layout.composerAbove,'Messages pass behind the composer');
    }

    const pools=['cash_management','stable','growth'];
    const candidateGroups=pools.map((bucket,index)=>({
      status:'ok',bucket,filter:{mode:'general',bucket},next_cursor:null,
      items:Array.from({length:8},(_,item)=>{
        const id=`test-${bucket}-${item}`;
        return {family_id:id,name:`规划候选${index+1}-${item+1}`,bucket,reason:'候选样例',
          reason_codes:[],evidence:{},share_classes:[{...candidateShare,product_id:id,detail_ref:id}]};
      }),
    }));
    const baseline={
      schema_version:'wealth-portfolio-plan-v1',context_id:'ctx',portfolio_id:'nova-plan-baseline',version:1,
      snapshot_id:'nova-plan-snapshot',asset_scope_id:'fixture',as_of:'2026-11-19T00:00:00Z',
      provider_id:'fixture',provider_version:'1',model_status:'ready',basis_kind:'assets',basis_status:'complete',
      basis_fen:500000,cash_residual_fen:0,buckets:pools.map(bucket=>({
        bucket,min_ratio:'0',target_ratio:'0.3',max_ratio:'1',target_fen:150000,current_fen:0,
      })),candidate_groups:candidateGroups,selected_positions:[],missing_fields:[],reasons:[],data_versions:{},
    };
    const snapshot={schema_version:'wealth-asset-snapshot-v1',context_id:'ctx',snapshot_id:baseline.snapshot_id,
      asset_scope_id:'fixture',basis_fen:500000,valuation_complete:true,positions:[],
      accounts:[{account_id:'A1',balance_fen:500000,available_fen:500000}],account_ids:['A1'],receivable_fen:0};
    activeWealthCard={...novaRedemption,version:1,command:{...novaRedemption.command,kind:'planning',products:[]},
      form:{candidate_groups:candidateGroups,baseline},
      view_context:{completed_stages:['match','selected'],selected_products:candidateGroups.map(group=>({
        product_id:group.items[0].family_id,product_version:1,bucket:group.bucket,
      }))}};
    await page.route('**/wealth/assets',route=>route.fulfill({json:{
      context_id:'ctx',cash:[{...account,available_fen:500000,balance_fen:500000}],lots:[],orders:[],
      receivable_fen:0,business_at:assetSummary.business_at,asset_summary:assetSummary,
    }}));
    await page.route('**/wealth/portfolio/snapshot',route=>route.fulfill({json:snapshot}));
    await page.route('**/nova/wealth-sessions/redemption-chat/cards/redemption-chat-task/view',route=>{
      const {version,...view}=route.request().postDataJSON();
      assert.equal(version,activeWealthCard.version);
      activeWealthCard={...activeWealthCard,view_context:{...activeWealthCard.view_context,...view}};
      return route.fulfill({json:{saved:true}});
    });
    const planningWrites=[];
    const planningChanges=async route=>{
      const {card_version,changes}=route.request().postDataJSON();
      assert.equal(card_version,activeWealthCard.version);
      if(!changes.advance){
        activeWealthCard={...activeWealthCard,version:card_version+1,view_context:{...activeWealthCard.view_context,
          cash_field:changes.budget_field==='invest'?'investment':changes.budget_field,cash_yuan:(changes.budget_fen/100).toFixed(2)}};
        return route.fulfill({json:{wealth_cards:[activeWealthCard]}});
      }
      planningWrites.push(changes);
      if(planningWrites.length===1){
        // A retry must use the same task and the current amount after a visible failure.
        return route.fulfill({status:503,json:{detail:'规划暂时不可用'}});
      }
      activeWealthCard={...activeWealthCard,version:card_version+1,
        form:{...activeWealthCard.form,portfolio:{...baseline,portfolio_id:'nova-plan-reviewed'}},
        view_context:{...activeWealthCard.view_context,cash_field:'reserve',cash_yuan:'0.00',
          completed_stages:[...activeWealthCard.view_context.completed_stages,'budget']}};
      return route.fulfill({json:{wealth_cards:[activeWealthCard]}});
    };
    await page.route('**/nova/task-sessions/redemption-chat/cards/wealth_planning/*/changes',planningChanges);
    await page.reload();
    const planning=page.locator('.nova-wealth-card');
    const buckets=planning.getByRole('region',{name:'候选产品',exact:true});
    await buckets.waitFor();
    const progress=planning.getByRole('list',{name:'办理进度'});
    assert.deepEqual((await progress.locator('.nova-wealth-progress-label').allTextContents()).slice(0,4),
      ['匹配条件','产品候选','已选产品','规划资金']);
    const fullHeight=await page.locator('.nova-task-workbench').evaluate(scroller=>{
      const body=scroller.closest('.agent-body');
      const composer=body.parentElement.querySelector('.agent-compose');
      body.scrollTop=0;scroller.scrollTop=0;
      const viewport=body.getBoundingClientRect(), workbench=scroller.getBoundingClientRect();
      const footer=composer.getBoundingClientRect();
      return {top:workbench.top-viewport.top,bottom:workbench.bottom,composerTop:footer.top,bodyEnd:viewport.bottom};
    });
    assert.ok(Math.abs(fullHeight.top)<2&&fullHeight.bottom>fullHeight.composerTop
      &&Math.abs(fullHeight.bodyEnd-fullHeight.bottom)<2,JSON.stringify(fullHeight));
    await buckets.getByRole('button',{name:'继续',exact:true}).click();
    const selectedReview=planning.getByRole('region',{name:'本次已选产品'});
    await selectedReview.getByRole('button',{name:'移除规划候选2-1',exact:true}).waitFor();
    assert.equal(await progress.locator('[aria-current="step"] .nova-wealth-progress-label').innerText(),'已选产品');
    await selectedReview.getByRole('button',{name:'继续',exact:true}).click();
    const reserve=planning.getByRole('textbox',{name:'保留现金金额'});
    const investment=planning.getByRole('textbox',{name:'本次投资金额'});
    const total=planning.getByRole('textbox',{name:'总投资金额'});
    for(const [input,nextInput,raw,expected] of [
      [reserve,investment,'12.','12.00'],[investment,total,'25.6','25.60'],[total,reserve,'50','50.00'],
    ]){
      if(input===investment){
        // Resume typing after the old save timer would have padded the integer.
        await input.fill('25');
        await page.waitForTimeout(800);
        assert.equal(await input.inputValue(),'25');
        await input.press('End');
        await input.pressSequentially('.6');
      }else await input.fill(raw);
      assert.equal(await input.inputValue(),raw);
      await input.press(input===total?'Shift+Tab':'Tab');
      assert.equal(await input.inputValue(),expected);
      await nextInput.focus();
    }
    assert.equal(await investment.inputValue(),'50.00');
    await reserve.fill('123.45');
    const review=planning.getByRole('button',{name:'继续核对所选产品'});
    // An explicit review always uses the current amount, even before a blur save.
    await review.evaluate(button=>button.click());
    await planning.getByRole('alert').waitFor();
    await page.waitForFunction(()=>[...document.querySelectorAll('.nova-wealth-card button')]
      .some(button=>button.textContent==='继续核对所选产品'&&!button.disabled));
    assert.equal(await reserve.inputValue(),'123.45');
    await reserve.fill('0');
    await review.click();
    await planning.getByRole('region',{name:'整体资产配置'}).waitFor();
    assert.deepEqual(planningWrites,[
      {budget_field:'reserve',budget_fen:12345,advance:'next_step'},
      {budget_field:'reserve',budget_fen:0,advance:'next_step'},
    ]);
    assert.equal(await progress.locator('[aria-current="step"] .nova-wealth-progress-label').innerText(),'配置建议');

    for(const kind of ['recommend','purchase']){
      const group={...candidateGroups[1],bucket:null,items:[candidateGroups[1].items[0]]};
      activeWealthCard={...novaRedemption,version:1,command:{...novaRedemption.command,kind,products:[]},
        form:{candidate_groups:[group]},
        view_context:{completed_stages:['match','selected'],selected_products:[{
          product_id:group.items[0].family_id,product_version:1,
        }]}};
      await page.reload();
      const candidates=planning.getByRole('region',{name:'产品候选',exact:true});
      await candidates.getByRole('button',{name:'继续',exact:true}).click();
      await selectedReview.getByRole('button',{name:'移除规划候选2-1',exact:true}).waitFor();
      await selectedReview.getByRole('button',{name:'继续',exact:true}).click();
      await planning.getByRole('textbox',{name:'规划候选2-1申购金额（元）'}).fill('150');
      const amounts=planning.getByRole('region',{name:'填写申购金额',exact:true});
      await amounts.getByRole('button',{name:'继续',exact:true}).click();
      const purchaseReview=planning.getByRole('region',{name:'申购合计与核对',exact:true});
      await purchaseReview.getByText(/已填写申购金额合计.*150/).waitFor();
      assert.equal(await purchaseReview.getByRole('button',{name:/统一申购全部已选/}).isEnabled(),true);
    }
    for(const [kind,products] of [
      ['assets',[]],['detail',[fund]],['compare',[fund,tieredFund]],['assessment',[]],['positions',[]],
    ]){
      activeWealthCard={...novaRedemption,version:1,command:{...novaRedemption.command,kind,
        products:products.map(product=>({product_id:product.product_id,product_version:product.version}))},
        view_context:{completed_stages:[],selected_products:[]}};
      await page.reload();
      const card=page.locator('[data-nova-task="wealth:redemption-chat-task"]');
      if(['assets','detail','compare'].includes(kind))await card.getByRole('button',{name:'展开',exact:true}).click();
      if(kind==='assets')await card.getByRole('region',{name:'本人理财资产'}).getByText(/持仓市值/).waitFor();
      if(kind==='detail'){
        const modal=page.getByRole('dialog',{name:'产品详情',exact:true});
        await modal.getByRole('heading',{name:fund.name,exact:true}).waitFor();
        await modal.getByRole('button',{name:'关闭',exact:true}).click();
      }
      if(kind==='compare'){
        const modal=page.getByRole('dialog',{name:'产品比较',exact:true});
        await modal.getByRole('table',{name:'所选产品比较'}).getByRole('row').last().waitFor();
        await modal.getByRole('button',{name:'关闭比较',exact:true}).click();
      }
      if(kind==='assessment')await card.getByRole('button',{name:'重新评估风险'}).waitFor();
      if(kind==='positions')await card.getByRole('region',{name:'勾选要赎回的持仓'}).getByText(fund.name,{exact:true}).waitFor();
    }

    await page.route('**/nova/execution-queues/empty-chat',route=>route.fulfill({json:null}));
    await page.getByRole('button',{name:/新建\/历史对话/}).click();
    await page.getByRole('button',{name:'＋ 新建对话',exact:true}).click();
    const moreExamples=novaPanel.getByRole('button',{name:'更多示例',exact:true});
    await moreExamples.waitFor();
    await moreExamples.click();
    await novaPanel.locator('#nova-help').waitFor();
    let finishReply;
    const replyGate=new Promise(resolve=>{finishReply=resolve;});
    await page.route('**/nova/chat/stream',async route=>{
      await replyGate;
      const reply={type:'done',reply:'隔离对话测试完成。',mode:'offline',tool_calls:[],session_id:emptySession.session_id};
      return route.fulfill({contentType:'text/event-stream',body:`data: ${JSON.stringify(reply)}\n\n`});
    });
    const chatInput=novaPanel.getByRole('textbox',{name:'向 NOVA 提问'});
    await chatInput.fill('隔离测试的第一条消息');
    await novaPanel.getByRole('button',{name:'发送',exact:true}).click();
    try{
      await novaPanel.getByText('隔离测试的第一条消息',{exact:true}).waitFor();
      assert.equal(await novaPanel.locator('.nova-help-toggle,#nova-help,.nova-home-suggestions,.nova-quick-prompts').count(),0);
    }finally{finishReply();}
    await novaPanel.getByText('隔离对话测试完成。',{exact:true}).waitFor();
  }
  assert.deepEqual(errors,[]);
  assert.ok(writes.every(p=>p.endsWith('/cancel-preview')||p.endsWith('/cards/operations')||p.endsWith('/wealth/workspace/reset')||p.endsWith('/wealth/actions')||p.endsWith('/wealth/redemptions/prepare')||p.endsWith('/payment-requests/R1/accept')||p.endsWith('/tasks/payment-task/confirm')||p.endsWith('/wealth/assessments')||p.endsWith('/wealth/assessments/assessment-fixture/confirm')||p.endsWith('/calendar/events')||p.endsWith('/bill-actions/BILL-HANDOFF/decision')||p.endsWith('/voice/transcriptions')),JSON.stringify(writes));
  console.log(JSON.stringify({width,transferGap:confirmation.y-form.y-form.height,ledgerPagination:true,cardPreviewInline:true,subscriptionPanelsInline:true,unexpectedExecutionRequests:0}));
  if (width === 1280) {
    await page.setViewportSize({width:1280,height:570});
    await page.getByRole('heading',{name:'请放大浏览器窗口'}).waitFor();
    assert.equal(await page.locator('.bank-sidebar').isVisible(),false);
    assert.equal(await page.locator('.modal-root').filter({visible:true}).count(),0);
    await page.setViewportSize({width:1280,height:900});
    await sub.getByRole('button',{name:'确认模拟扣费',exact:true}).waitFor();
    await page.locator('.bank-sidebar [data-destination="wealth"]').click();
    await page.locator('.wealth-tabs-row .explanation-trigger').waitFor();
    const compactTabs=page.locator('.wealth-tabs-row [role="tablist"]');
    const fullyVisible=await compactTabs.evaluate(list=>{
      const bounds=list.getBoundingClientRect();
      return list.scrollWidth<=list.clientWidth+1 && [...list.querySelectorAll('[role="tab"]')].every(tab=>{
        const item=tab.getBoundingClientRect();
        return item.left>=bounds.left-1 && item.right<=bounds.right+1;
      });
    });
    assert.equal(fullyVisible,true,'The product research tab must be fully visible in the compact workspace');
    const productTab=compactTabs.getByRole('tab',{name:'产品查询与比较'});
    await productTab.click();
    assert.equal(await productTab.getAttribute('aria-selected'),'true');
    await page.screenshot({path:'.deps/workspace-redesign/wealth-compact-1280.png'});
    await page.setViewportSize({width:1000,height:900});
    await page.getByRole('heading',{name:'请放大浏览器窗口'}).waitFor();
  }
  await page.close();
 }
 const mobile = await browser.newPage({viewport:{width:1600,height:1000},
   userAgent:'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148 Safari/604.1'});
 const mobileRequests = [];
 await mobile.route('**/api/**', route => {mobileRequests.push(route.request().url());return route.abort();});
 await mobile.goto(process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:3000/');
 await mobile.getByRole('heading',{name:'请使用电脑浏览器打开 NOVA'}).waitFor();
 assert.equal(await mobile.locator('.login-submit').count(),0);
 assert.deepEqual(mobileRequests,[]);
 if (process.env.WORKSPACE_PORTFOLIO_URL) {
   await mobile.goto(process.env.WORKSPACE_PORTFOLIO_URL);
   await mobile.getByRole('heading',{name:'请使用电脑浏览器打开 NOVA'}).waitFor();
   assert.deepEqual(mobileRequests,[]);
 }
 const merchant = await browser.newPage({viewport:{width:1280,height:900}});
 await merchant.addInitScript(()=>{
   localStorage.setItem('token','layout-only');
   localStorage.setItem('bank-user',JSON.stringify({user_id:'U007',name:'测试花店',phone:'00000000000'}));
 });
 await merchant.route('**/api/**', route => {
   const req = route.request();
   const pathname = new URL(req.url()).pathname;
   const failed = pathname.endsWith('/accounts/U007/accounts');
   return route.fulfill({status:failed?503:200,contentType:'application/json',json:failed?{}:req.method()==='GET'?[]:{}});
 });
 await merchant.goto(process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:3000/');
 await merchant.getByRole('heading',{name:'测试花店 · 商户工作台'}).waitFor();
 await merchant.locator('.merchant-balance').getByText('余额暂不可用').waitFor();
 assert.equal(await merchant.locator('.merchant-balance > strong').innerText(),'—');
 await merchant.setViewportSize({width:1100,height:900});
 await merchant.getByRole('heading',{name:'请放大浏览器窗口'}).waitFor();
 assert.ok(!await merchant.locator('.merchant-app').isVisible());
 await merchant.setViewportSize({width:1101,height:900});
 await merchant.getByRole('heading',{name:'测试花店 · 商户工作台'}).waitFor();
 console.log('Desktop size limits, state restoration and wide mobile user agent verified');
}finally{await browser.close();}
