import { createRequire } from 'module';
import { chromium } from '/tmp/dv-browser/node_modules/playwright/index.mjs';
import fs from 'fs';
import http from 'http';
import path from 'path';
import assert from 'assert';
import crypto from 'crypto';
import { execFileSync } from 'child_process';

const repo=process.argv[2], out=process.argv[3];
const D=createRequire(import.meta.url)(path.join(repo,'web/home-services-demo/docvault.js'));
const root=path.join(repo,'web/home-services-demo');
const fx=JSON.parse(fs.readFileSync(path.join(root,'test/fixture_regtest_tx.json'),'utf8'));
const results=[],errors=[];
const server=http.createServer((req,res)=>{
 const u=new URL(req.url,'http://localhost');
 const p=path.join(root,u.pathname==='/'?'index.html':u.pathname);
 if(!p.startsWith(root)||!fs.existsSync(p)||!fs.statSync(p).isFile()){res.writeHead(404);res.end();return;}
 const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.json':'application/json'};
 res.writeHead(200,{'Content-Type':types[path.extname(p)]||'application/octet-stream'});
 res.end(fs.readFileSync(p));
});
await new Promise(r=>server.listen(0,'127.0.0.1',r));
const url='http://127.0.0.1:'+server.address().port+'/';
let browser;
async function check(name,fn){
 try{const detail=await fn();results.push({name,ok:true,detail:detail??''});console.log('PASS',name,detail??'');}
 catch(e){results.push({name,ok:false,detail:String(e)});console.error('FAIL',name,e);}
}
try{
 browser=await chromium.launch({headless:true});
 const page=await browser.newPage({viewport:{width:1280,height:1000},acceptDownloads:true});
 page.on('pageerror',e=>errors.push(String(e)));
 page.on('console',m=>{if(m.type()==='error')errors.push(m.text());});
 let mode='confirmed';
 await page.route('https://signet-api.mastercoin.org/**',async route=>{
   if(mode==='missing')return route.fulfill({status:404,headers:{'Access-Control-Allow-Origin':'*'},body:'{}'});
   return route.fulfill({status:200,contentType:'application/json',headers:{'Access-Control-Allow-Origin':'*'},
     body:JSON.stringify({confirmations:mode==='unconfirmed'?0:1,outputs:D.txOutputScripts(D.hexToBytes(fx.tx_hex)).map((s,n)=>({n,scriptpubkey:D.bytesToHex(s)}))})});
 });
 const file={name:'document.txt',mimeType:'text/plain',buffer:Buffer.from('Mastercoin home-services document vault regtest proof\n')};
 await page.goto(url);
 await check('page loads with experimental label',async()=>{
   assert.match(await page.title(),/Mastercoin/);
   assert.match(await page.locator('.banner').innerText(),/Experimental.*Signet only.*not audited.*no real funds/);
   assert.doesNotMatch(await page.content(),/life.?chain|nxh|lemonis|marcus/i);
 });
 await check('empty commitment is rejected',async()=>{
   await page.click('#btn-commit');
   await page.waitForFunction(()=>document.querySelector('#out-commit').textContent.includes('BAD INPUT'));
 });
 await check('browser commitment matches Python and receipt downloads',async()=>{
   await page.setInputFiles('#commit-file',file);
   await page.click('#btn-commit');
   await page.waitForFunction(()=>document.querySelector('#out-commit').textContent.includes('commitment:'));
   const txt=await page.locator('#out-commit').innerText();
   const [dl]=await Promise.all([page.waitForEvent('download'),page.click('#btn-receipt')]);
   const receipt=JSON.parse(fs.readFileSync(await dl.path(),'utf8'));
   const expected=JSON.parse(execFileSync('python3',[path.join(repo,'contrib/mastercoin/tools/doc_vault_anchor.py'),'commit','--file','/tmp/dv-document.txt'],{encoding:'utf8'}));
   assert.equal(receipt.file_sha256,crypto.createHash('sha256').update(file.buffer).digest('hex'));
   const py=execFileSync('python3',['-c',
    "import sys,json;sys.path.insert(0,sys.argv[1]);import doc_vault_anchor as d;from pathlib import Path;print(json.dumps(d.commit_for(Path('/tmp/dv-document.txt').read_bytes(),bytes.fromhex(sys.argv[2]),1)))",
    path.join(repo,'contrib/mastercoin/tools'),receipt.salt_hex],{encoding:'utf8'});
   const p=JSON.parse(py);
   assert.equal(receipt.op_return_hex,p.op_return_hex);
   assert.equal(receipt.network,'signet');
   return 'receipt downloaded; bytes match Python';
 });
 async function verify(name,expected,options={}){
   await check(name,async()=>{
     mode=options.mode||'confirmed';
     await page.fill('#verify-txid',options.txid??fx.txid);
     await page.fill('#verify-salt',options.salt??fx.salt_hex);
     await page.setInputFiles('#verify-file',options.file||file);
     await page.evaluate(()=>document.querySelector('#out-verify').textContent='pending');
     await page.click('#btn-verify');
     await page.waitForFunction(()=>document.querySelector('#out-verify').textContent!=='pending');
     const got=await page.locator('#out-verify').innerText();
     assert.ok(got.startsWith(expected),'got '+got+', expected '+expected);
     return got;
   });
 }
 await verify('browser verifies recorded regtest transaction (API response replayed)','MATCH');
 await page.screenshot({path:path.join(out,'browser-match.png'),fullPage:true});
 await verify('browser rejects modified file','MISMATCH',{file:{name:'changed.txt',mimeType:'text/plain',buffer:Buffer.from('changed')}});
 await verify('browser rejects wrong salt','MISMATCH',{salt:'09'.repeat(32)});
 await verify('browser rejects unconfirmed transaction','NOT CONFIRMED',{mode:'unconfirmed'});
 await verify('browser reports missing transaction','TX NOT FOUND',{mode:'missing'});
 await verify('browser rejects invalid txid','BAD INPUT',{txid:'invalid'});
 await check('receipt fills verification fields',async()=>{
   await page.fill('#verify-txid','');await page.fill('#verify-salt','');
   const receipt={v:1,network:'signet',file_sha256:fx.file_sha256,salt_hex:fx.salt_hex,anchor_txid:fx.txid};
   await page.setInputFiles('#verify-receipt',{name:'receipt.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(receipt))});
   await page.waitForFunction(t=>document.querySelector('#verify-txid').value===t,fx.txid);
   assert.equal(await page.locator('#verify-salt').inputValue(),fx.salt_hex);
 });
 await check('opened directly as a local file',async()=>{
   const p=await browser.newPage();
   p.on('pageerror',e=>errors.push(String(e)));
   await p.goto('file://'+path.join(root,'index.html'));
   await p.setInputFiles('#commit-file',file);
   await p.click('#btn-commit');
   await p.waitForFunction(()=>document.querySelector('#out-commit').textContent.includes('commitment:'));
   await p.close();
 });
 await check('mobile layout',async()=>{
   await page.setViewportSize({width:390,height:844});
   const widths=await page.evaluate(()=>({scroll:document.documentElement.scrollWidth,inner:innerWidth}));
   await page.screenshot({path:path.join(out,'browser-mobile.png'),fullPage:true});
   assert.ok(widths.scroll<=widths.inner,JSON.stringify(widths));
   return JSON.stringify(widths);
 });
 await check('browser has no unexpected console or page errors',async()=>{
   const unexpected=errors.filter(e=>!e.includes('404'));
   assert.deepEqual(unexpected,[]);
   return JSON.stringify(errors);
 });
}catch(e){results.push({name:'browser setup',ok:false,detail:String(e)});console.error(e);}
finally{
 if(browser)await browser.close();
 server.close();
 fs.writeFileSync(path.join(out,'browser-results.json'),JSON.stringify({head_sha:process.env.HEAD_SHA,results,errors},null,2));
}
process.exit(results.length&&results.every(r=>r.ok)?0:1);
