import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
const outputDirectory=dirname(fileURLToPath(import.meta.url));
const {chromium}=createRequire(join(process.cwd(),'package.json'))('playwright');
const port=readFileSync('/tmp/xy-proof-port','utf8');
const browser=await chromium.launch({executablePath:'/usr/bin/chromium',headless:true,args:['--no-sandbox','--disable-dev-shm-usage','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
const page=await browser.newPage({viewport:{width:1200,height:720},deviceScaleFactor:1});
const records={};
for(const name of ['between','ramp','dropout']) {
 await page.goto(`http://127.0.0.1:${port}/${name}`);
 await page.waitForFunction(()=>window.__fcProbeView?.gpuTraces[0]?._cpu);
 const target=await page.evaluate(name=>{
  const v=window.__fcProbeView;v._drawNow();const g=v.gpuTraces[0];
  let x, oldCandidates=null;
  if(name==='between') x=v._projectDataPoint('x','y',1.72,0)[0]-v.plot.x;
  if(name==='ramp') x=v._projectDataPoint('x','y',580000,0)[0]-v.plot.x;
  if(name==='dropout') {
    for(let k=50;k<950;k++) {
      const cx=v.plot.w*k/1000;
      const cs=v.gpuTraces.map(g=>v._bandCandidate(g,'x',v._bandTarget(g,'x',cx,20)));
      if(cs.some(c=>!c))continue;
      const anchor=cs.reduce((a,b)=>Math.abs(a.px-cx)<Math.abs(b.px-cx)?a:b);
      if(cs.some(c=>Math.abs(c.px-anchor.px)>0.5)) {
        x=cx; oldCandidates=cs.map(c=>({series:c.g.trace.name,index:c.index,x:c.x,px:c.px,omittedBefore:Math.abs(c.px-anchor.px)>0.5}));break;
      }
    }
    if(x===undefined)throw Error('No original M4 dropout found in sweep');
  }
  const r=v.canvas.getBoundingClientRect();
  return {clientX:r.left+x,clientY:r.top+v.plot.h*0.12,oldCandidates};
 },name);
 await page.mouse.move(target.clientX,target.clientY);
 await page.waitForFunction(()=>{
   const v=window.__fcProbeView;
   return v._bandRows?.length>=2 && v._bandPicks?.size===0 && v._hoverTargets.every(h=>h.g.tier!=='decimated'||h.exactPoint);
 });
 await page.evaluate(async()=>{await Promise.all(window.__pending);const v=window.__fcProbeView;v._drawNow();await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));});
 const state=await page.evaluate(()=>{
  const v=window.__fcProbeView;
  return {title:v.tooltip.querySelector('[data-xy-slot="tooltip_title"]').textContent,rows:v._bandRows,tooltip:v.tooltip.textContent,
    cursor:v._tooltipCursor.style.left,targets:v._hoverTargets.map(h=>({series:h.g.trace.name,sampledIndex:h.index,exactPoint:h.exactPoint})),tiers:v.gpuTraces.map(g=>g.tier)};
 });
 records[name]={pointer:target,...state};
 await page.screenshot({path:join(outputDirectory,`${name}.png`)});
}
records._capture={code_head:execFileSync('git',['rev-parse','HEAD'],{encoding:'utf8'}).trim(),browser:'/usr/bin/chromium',seed:7,method:'Real mouse events, XY WebGL client, and canonical channel.handle_message replies'};
writeFileSync(join(outputDirectory,'metadata.json'),JSON.stringify(records,null,2));
await browser.close();
