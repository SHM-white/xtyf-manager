'use strict';
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const path = require('node:path');
const fs = require('node:fs/promises');
const playwright = require('playwright');

async function exercise(page, base, root, engine) {
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.setDefaultTimeout(18000);
  await page.goto(base+'/login');
  const post = (url,data)=>page.evaluate(async ({url,data})=>{
    const token=(await (await fetch('/api/csrf')).json()).csrf_token;
    const response=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':token},
      body:JSON.stringify(data)});
    const result=await response.json();
    if (!response.ok || result.code || result.ok===false) throw Error(url+JSON.stringify(result));
    return result;
  },{url,data});
  const password='browser-test-initial';
  await post('/login',{username:'admin',password});
  await post('/api/password',{old:password,new:'new-test-password-2026'});
  await page.goto(base+'/invoices/');
  for (const [index,amount] of ['12.34','7.66'].entries()) {
    const tmp_path = await page.evaluate(async idx=>{
      const data = new FormData();
      data.append('file',new Blob(['%PDF-1.4\n% package '+idx+'\n%%EOF'],{type:'application/pdf'}),'sample.pdf');
      return (await (await fetch('/invoices/api/upload',{method:'POST',body:data})).json()).tmp_path;
    },index);
    await post('/invoices/api/upload/confirm',{tmp_path,month:'2026.12',date:'2026-12-29',amount,
      vendor:'合成供应商',invoice_number:'1234567890123456789'+index,submitter_id:1,status:'未报销'});
  }
  const bill=await post('/funds/api/records',{request_id:'test-package-'+engine,record_type:'出',
    amount:'20.00', applicant:'旧账申请人',handler:'测试经手人',source_dest:'合成旧支出',record_date:'2026-12-28',invoice_count:2});
  await post('/funds/api/records/'+bill.id+'/review',{version:1});
  await page.goto(base+'/funds/');
  await page.locator('[data-bs-target="#t-records"]').click();
  await page.locator('[data-payment-operation="backfill"]').click();
  await page.locator('#personalPaymentOwner').selectOption('1');
  await page.locator('#personalPaymentReason').fill('按实际付款凭证补录');
  await page.locator('#personalPaymentSuggest').click();
  await page.locator('#paymentApply').click();
  const checked = page.locator('#personalPaymentChoices input:checked');
  assert.equal(await checked.count(),2);
  const changed = await checked.first().inputValue();
  await post('/invoices/api/invoice/update',{id:changed,invoice_number:'99999999999999999999'});
  await page.locator('#personalPaymentSave').click();
  await page.locator('#personalPaymentError').filter({hasText:'票号已变化'}).waitFor();
  await page.locator('#personalPaymentReload').click();
  await page.locator('#personalPaymentTotal').filter({hasText:'已选 1 张'}).waitFor();
  assert.equal(await checked.count(),1);
  await page.locator('#personalPaymentChoices input:not(:checked)').check();
  await page.locator('#personalPaymentReload').click();
  await page.locator('#personalPaymentTotal').filter({hasText:'金额相符'}).waitFor();
  assert.equal(await checked.count(),2);
  assert.equal(await page.locator('#personalPaymentReason').inputValue(),'按实际付款凭证补录');
  const folder=path.join(root,'invoices','测试历史发票');
  await fs.mkdir(folder,{recursive:true});
  for (let i=0;i<50;i++) await fs.writeFile(path.join(folder,'合成-'+i+'-3.00元-器件.pdf'),'%PDF-1.4\n% '+i+'\n%%EOF');
  await post('/invoices/api/refresh',{});
  const [saved]=await Promise.all([
    page.waitForResponse(r=>r.url().endsWith('/personal-reimbursement') && r.request().method()==='POST'),
    page.locator('#personalPaymentSave').click()
  ]);
  assert.equal(saved.status(),200,await saved.text());
  await page.locator('#personalPayment').waitFor({state:'hidden'});
  await page.locator('[data-payment-operation="correct"]').click();
  await page.locator('#personalPaymentTotal').filter({hasText:'金额相符'}).waitFor();
  await checked.first().uncheck();
  assert.equal(await checked.count(),1);
  await page.locator('#personalPayment .modal-footer [data-bs-dismiss]').click();
  await page.locator('#personalPayment').waitFor({state:'hidden'});
  await page.goto(base+'/invoices/');
  const rows=page.locator('#invoiceTableBody tr');
  await rows.first().waitFor();
  await rows.filter({hasText:'已个人报销'}).first().waitFor();
  await rows.first().locator('input[type=checkbox]').check();
  await page.locator('#pagination').getByRole('button',{name:'下一页'}).click();
  await page.locator('#pagination button.active').filter({hasText:'2'}).waitFor();
  await rows.first().locator('input[type=checkbox]').check();
  await page.locator('#packageSummary').filter({hasText:'2 张'}).waitFor();
  await page.locator('#packageOpen').click();
  await page.locator('#packageList button').first().click();
  assert.equal(await page.locator('#packageList .package-line').count(),1);
  await page.locator('#packageClose').click();
  await page.locator('#packageBudget').fill('20.00');
  await page.locator('#packageSuggest').click();
  await page.locator('#packageNote').filter({hasText:'金额相符'}).waitFor();
  await page.locator('#packageActions button').click();
  await page.locator('#packageProject').fill('实训材料项目');
  await page.locator('#packageRecipient').fill('接收人甲');
  await page.locator('#packageConfirm').check();
  const fits=()=>page.evaluate(()=>{
    const d=document.querySelector('#packageModal .modal-content');
    return document.documentElement.scrollWidth<=window.innerWidth+2 && d.scrollWidth<=d.clientWidth+2;
  });
  assert.ok(await fits(), 'no horizontal overflow');
  if (process.env.FINANCE_SCREENSHOTS) await page.screenshot({path:'.build-tools/finance-'+engine+'.png'});
  let assignments=0;
  page.on('request',request=>{
    if(request.url().endsWith('/invoices/api/packages') && request.method()==='POST') assignments++;
  });
  if (engine==='webkit') {
    await page.route('**/invoices/api/packages/*/download',route=>route.fulfill({
      status:503,json:{error:'模拟下载中断'}
    }),{times:1});
    await page.locator('#packageSubmit').click();
    await page.locator('#packageError').filter({hasText:'模拟下载中断'}).waitFor();
  }
  const startDownload = engine==='webkit' ? page.locator('#packageActions').getByText('重新下载') : page.locator('#packageSubmit');
  const [download]=await Promise.all([page.waitForEvent('download'),startDownload.click()]);
  assert.match(download.suggestedFilename(),/20\.00元.*\.zip$/);
  assert.equal(await download.failure(),null);
  assert.equal(assignments,1);
  await page.locator('#packageClose').click();
  await page.locator('#pagination').getByRole('button',{name:'1',exact:true}).click();
  const assigned = rows.filter({hasText:'已分配 · 实训材料项目'});
  await assigned.first().locator('input[type=checkbox]').check();
  await page.locator('#packageOpen').click();
  await page.locator('#packageList').getByText(/已分配给/).waitFor();
  assert.equal(await page.locator('#packageSubmit').isVisible(),false);
  await page.locator('#packageClose').click();
  await page.locator('#packageHistory').click();
  await page.locator('#packageList summary').click();
  assert.equal(await page.locator('#packageList .package-line').count(),2);
  await page.locator('#packageList').getByText('撤销分配').click();
  await page.getByLabel('撤销原因').fill('分配核对回归');
  await page.locator('#packageList').getByText('确认撤销').click();
  await page.locator('#packageList').getByText(/已撤销/).waitFor();
  assert.ok(await fits());
  await page.locator('#packageClose').click();
  await page.goto(base+'/invoices/?scope=mine');
  await rows.first().waitFor();
  assert.ok(!await page.locator('#packageOpen').isVisible());
  assert.deepEqual(errors,[]);
  console.log(engine+': backfill, reload, unrelated scan, two statuses, cross-page selection, budget, ZIP, history, revoke PASS');
}

async function check(engine) {
  const server=spawn(process.env.REVIEW_PYTHON || 'python',['-B','tests/browser/server.py'],{
    cwd:path.resolve(__dirname,'../..'),env:{...process.env,PYTHONUTF8:'1',INVOICE_CORRECTOR_MEMBER_ID:'1',
      FUNDS_PERSONAL_REVIEWER_ID:'1'},stdio:['ignore','pipe','pipe']
  });
  let out='',log='',browser,page;
  server.stderr.on('data',data=>log+=data);
  try {
    const [,base,root]=await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(Error('server timeout')),40000);
      server.stdout.on('data',chunk=>{
        out+=chunk;
        const match=out.match(/BROWSER_URL=(\S+)\r?\nBROWSER_ROOT=([^\r\n]+)\r?\n/);
        if (match) { clearTimeout(timer);resolve(match); }
      });
      server.once('exit',code=>{clearTimeout(timer);reject(Error('server exited '+code));});
    });
    browser=await playwright[engine].launch({headless:true});
    page=await browser.newPage({viewport:{width:engine==='webkit'?390:1366,height:864},serviceWorkers:'block'});
    await exercise(page,base,root,engine);
  } catch (err) {
    console.error(engine,err,log.slice(-1600));
    if (page && process.env.FINANCE_SCREENSHOTS) await page.screenshot({path:'.build-tools/finance-error-'+engine+'.png'});
    throw err;
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
}
(async()=>{for(const engine of ['chromium','webkit'])await check(engine);})()
  .catch(()=>{process.exitCode=1;});
