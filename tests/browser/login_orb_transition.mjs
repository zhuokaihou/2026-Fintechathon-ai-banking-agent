// Real production UI, fully intercepted synthetic APIs. No bank writes or LLM calls.
import {pathToFileURL} from 'node:url';
import {mkdir} from 'node:fs/promises';
import assert from 'node:assert/strict';
const {chromium}=await import(pathToFileURL(process.env.PORTFOLIO_PLAYWRIGHT_MODULE).href);
const browser=await chromium.launch({executablePath:process.env.PORTFOLIO_BROWSER_EXE,headless:true});
const output='.deps/login-orb-check';await mkdir(output,{recursive:true});
try{
 for(const [width,reducedMotion] of [[1440,'no-preference'],[1280,'no-preference'],[1280,'reduce']]){
  const page=await browser.newPage({viewport:{width,height:width===390?844:1000},reducedMotion});
  const errors=[];page.on('pageerror',e=>errors.push(String(e)));
  let reject=true;
  const sessionId='past-chat';
  const checkLogout=width===1440;
  let creates=0;
  const past={session_id:sessionId,title:'既有会话'};
  const blank={session_id:'blank-chat',title:'新对话'};
  await page.route('**/api/**',async route=>{
   const path=new URL(route.request().url()).pathname;
   const json=data=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(data)});
   if(path.endsWith('/auth/login')){
    await new Promise(resolve=>setTimeout(resolve,180));
    return reject?route.fulfill({status:401,contentType:'application/json',body:JSON.stringify({detail:'隔离验证：密码错误'})}):json({access_token:'isolated',user:{user_id:'UI-ISOLATED',name:'隔离用户',phone:'13800000001'}});
   }
   if(checkLogout && path.endsWith('/bank/nova/conversations')) {
    if(route.request().method()==='POST') {
     assert.equal((await route.request().allHeaders()).authorization,'Bearer isolated');
     creates+=1;
     return json(blank);
    }
    // Keep the older chat first to verify that sign-out prepared the next selection.
    return json(creates ? [past,blank] : [past]);
   }
   if(checkLogout && path.endsWith('/bank/nova/conversations/'+sessionId)) {
    await new Promise(resolve=>setTimeout(resolve,280));
    return json({...past,messages:[{role:'user',content:'这是一条既有消息'}]});
   }
   if(checkLogout && path.endsWith('/bank/nova/conversations/'+blank.session_id)) return json({...blank,messages:[]});
   if(path.includes('/nova/task-sessions/')) return json({session_id:path.split('/').at(-1),session_version:1,transfer_tasks:[],collection_cards:[]});
   if(path.includes('/nova/execution-queues/')) return json(null);
   if(path.endsWith('/security/status'))return json({locks:[],trade_locked:false,message:''});
   if(path.endsWith('/system/time'))return json({server_time_utc:new Date().toISOString(),business_timezone:'Asia/Shanghai'});
   if(path.endsWith('/voice/status'))return json({ready:false,message:'隔离',max_seconds:30,max_bytes:1000});
   if(path.includes('/bills/')||path.endsWith('/asset-summary'))return route.fulfill({status:503,contentType:'application/json',body:'{}'});
   if(path.endsWith('/totp/status'))return json({enabled:false});
   return json(route.request().method()==='GET'?[]:{});
  });
  await page.goto(process.env.WORKSPACE_TEST_URL || 'http://127.0.0.1:3000/');
  await page.locator('.nova-global-orb[data-ready="true"]').waitFor();
  assert.equal(await page.locator('link[rel="icon"]').getAttribute('href'),'/nova.svg');
  assert.equal((await page.request.get(new URL('/nova.svg',page.url()).href)).status(),200);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.getByLabel('手机号',{exact:true}).fill('13800000001');await page.getByLabel('密码',{exact:true}).fill('password123');
  await page.evaluate(()=>window.loginCanvas=document.querySelector('.nova-global-orb canvas'));
  await page.screenshot({path:`${output}/login-${width}.png`});
  await page.getByRole('button',{name:'登录 NOVA',exact:false}).click();
  await page.getByRole('button',{name:'正在登录…',exact:false}).waitFor();
  await page.getByRole('alert').filter({hasText:'密码错误'}).waitFor();
  assert.equal(await page.locator('.login-header').isVisible(),true);
  reject=false;
  await page.evaluate(()=>{
   window.orbFrames=[];
   const sample=t=>{
    const orb=document.querySelector('.nova-global-orb'),home=document.querySelector('.home-workspace');
    const login=document.querySelector('.login-page'),form=login?.querySelector('.login-form');
    const phase=document.documentElement.dataset.novaAuth;
    const panel=phase==='leaving'?login:home, style=panel&&getComputedStyle(panel);
    const progress=Number(style?.getPropertyValue('--nova-auth-progress'));
    const mask=style?.maskImage;
    const surface=panel?.getBoundingClientRect(), ball=orb.getBoundingClientRect();
    const originError=surface&&Math.hypot(
      surface.left+parseFloat(style.getPropertyValue('--nova-auth-x'))-ball.left-ball.width/2,
      surface.top+parseFloat(style.getPropertyValue('--nova-auth-y'))-ball.top-ball.height/2);
    window.orbFrames.push({t,phase,transform:orb.style.transform,visibility:style?.visibility,opacity:style?.opacity,
      orbOpacity:Number(getComputedStyle(orb).opacity),restoring:!!home?.querySelector('[data-orb-pending]'),
      ball:[ball.x,ball.y,ball.width],
      progress,mask,originError,inert:document.getElementById('root').inert,pointer:style?.pointerEvents,
      pending:form?.getAttribute('aria-busy')==='true'&&!phase,
      formVisible:form&&getComputedStyle(form).visibility==='visible'});
    if(!window.orbDone)requestAnimationFrame(sample);
   };
   requestAnimationFrame(sample);
  });
  await page.getByRole('button',{name:'登录 NOVA',exact:false}).click();
  await page.waitForFunction(()=>document.querySelector('.home-workspace')&& !document.documentElement.dataset.novaAuth);
  await page.waitForFunction(()=>window.orbFrames.filter(frame=>!frame.phase&&frame.t>window.orbFrames.findLast(item=>item.phase)?.t).length>=5 || matchMedia('(prefers-reduced-motion: reduce)').matches);
  const result=await page.evaluate(()=>{
   window.orbDone=true;
   const frames=phase=>window.orbFrames.filter(f=>f.phase===phase);
   return {sameCanvas:window.loginCanvas===document.querySelector('.nova-global-orb canvas'),
    pending:window.orbFrames.filter(f=>f.pending),exit:frames('leaving'),move:frames('moving'),reveal:frames('revealing'),
    landed:window.orbFrames.slice(window.orbFrames.findLastIndex(f=>f.phase==='moving')+1),
    interactive:!document.getElementById('root').inert};
  });
  assert.equal(result.sameCanvas,true);
  assert.ok(result.pending.length&&result.pending.every(f=>f.formVisible));
  assert.equal(result.interactive,true);
  const duration=frames=>frames.at(-1)?.t-frames[0]?.t;
  if(reducedMotion==='reduce'){
   assert.equal(result.exit.length+result.move.length+result.reveal.length,0);
  }else{
   for(const fade of [result.exit,result.reveal]){
    assert.ok(duration(fade)>=310&&duration(fade)<=450,JSON.stringify(result));
    assert.ok(fade.every(f=>f.inert&&f.pointer==='none'));
    assert.ok(fade.every(f=>f.mask.startsWith('radial-gradient')&&f.originError<8));
    assert.ok(fade.some(f=>f.progress>0&&f.progress<1));
   }
   assert.ok(result.exit[0].progress>result.exit.at(-1).progress);
   assert.ok(result.reveal[0].progress<result.reveal.at(-1).progress);
   const actualTravel=result.move.filter(frame=>!frame.restoring);
   assert.ok(duration(actualTravel)>=450&&duration(actualTravel)<=650,JSON.stringify(result));
   if(checkLogout){
    const waiting=result.move.filter(frame=>frame.restoring);
    assert.ok(waiting.length>5);
    assert.equal(new Set(waiting.map(frame=>frame.transform)).size,1);
   }
   const landing=result.landed[0].ball;
   assert.ok(result.landed.every(frame=>frame.orbOpacity>.9&&frame.ball.every((value,index)=>Math.abs(value-landing[index])<2)),
     'The orb must stay visible at the same landing point during and after the reveal');
   assert.ok(result.move.every(f=>f.visibility==='hidden'&&f.opacity==='0'&&f.inert),
     'The moving orb is the only visible layer even when descendants override visibility');
   assert.ok(new Set(result.move.map(f=>f.transform)).size>5);
  }
  await page.screenshot({path:`${output}/home-${width}.png`});
  if(checkLogout) {
   await page.getByText('这是一条既有消息',{exact:true}).waitFor();
   assert.equal(creates,0);
   const logout=page.getByRole('button',{name:'退出登录'});
   await page.getByRole('button',{name:'账户菜单'}).click();
   await logout.click();
   await page.locator('.login-form').waitFor();
   assert.equal(creates,1);
   async function loginAgain() {
    await page.getByLabel('手机号',{exact:true}).fill('13800000001');
    await page.getByLabel('密码',{exact:true}).fill('password123');
    await page.getByRole('button',{name:'登录 NOVA',exact:false}).click();
    await page.waitForFunction(()=>document.querySelector('.home-workspace')&&!document.documentElement.dataset.novaAuth);
    await page.getByText('今天想办理什么？',{exact:true}).waitFor();
    assert.equal(creates,1);
   }
   await loginAgain();
   await page.getByRole('button',{name:'账户菜单'}).click();
   await logout.click();
   await page.locator('.login-form').waitFor();
   assert.equal(creates,1);
   await loginAgain();
   await page.getByRole('button',{name:'对话',exact:true}).click();
   await page.getByRole('button',{name:'查看历史对话',exact:true}).click();
   await page.getByRole('button',{name:'既有会话',exact:true}).click();
   await page.getByText('这是一条既有消息',{exact:true}).waitFor();
  }
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({width,reducedMotion,exitDuration:duration(result.exit),moveDuration:duration(result.move),revealDuration:duration(result.reveal),sameCanvas:result.sameCanvas}));
  await page.close();
 }
}finally{await browser.close();}
