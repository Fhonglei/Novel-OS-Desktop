import { readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { setTheme,captureEvidence } from './browser-probe.mjs';

/** 旧验收入口共用本实现；只接受明确的隔离环境状态文件。 */
export async function runReview(scope='workspace') {
  const statePath=process.env.UI_REVIEW_STATE ?? 'D:/Novel-OS-Desktop/.tmp/ui-completion-20260912/qa-state.json';
  const state=JSON.parse(await readFile(statePath,'utf8'));
  const runtime=resolve(state.runtime).replaceAll('\\','/');
  if(!runtime.startsWith('D:/Novel-OS-Desktop/.tmp/')||!/^http:\/\/127\.0\.0\.1:\d+$/.test(state.frontend)||state.frontend.endsWith(':8760')) throw new Error('只允许隔离数据服务参与验收。');
  const module=process.env.PLAYWRIGHT_MODULE ?? 'D:/Novel-OS-Desktop/.tmp/ui-completion-20260912/browser/node_modules/playwright/index.mjs';
  const {chromium}=await import(pathToFileURL(module));
  const browser=await chromium.launch({executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe',headless:true});
  const page=await browser.newPage({deviceScaleFactor:1,timezoneId:'Asia/Shanghai'});
  const directory=resolve(statePath,'..','verification-'+scope+'-'+Date.now());
  const results=[];
  try {
    await page.goto(state.frontend);
    await page.evaluate(s=>localStorage.setItem('novel-os.lastPlace.v1',JSON.stringify({place:'workspace',projectId:s.projectId,chapterId:s.chapterId})),state);
    for(const width of [1366,1024])for(const theme of ['dark','light']) {
      await page.setViewportSize({width,height:768});await setTheme(page,theme);await page.locator('.cm-content').waitFor();
      if(scope==='bible') {
        await page.keyboard.press('Control+k');
        await page.getByRole('button',{name:'写作 设定',exact:true}).click();
        for(const category of ['角色','伏笔','叙事线']) {
          await page.locator('.ov-nav-item').filter({hasText:category}).click();
          await page.locator('.bible-main').waitFor();
          results.push(await captureEvidence(page,{theme,name:`${category}-${width}-${theme}`,directory}));
        }
      } else results.push(await captureEvidence(page,{theme,name:`workspace-${width}-${theme}`,directory}));
    }
    await writeFile(directory+'/results.json',JSON.stringify(results,null,2));
    const failed=results.filter(r=>r.failures.length||r.unmeasured.length||r.layout.overflow);
    console.log(JSON.stringify({directory,samples:results.map(r=>({name:r.name,theme:r.actual.theme,sha256:r.sha256,failures:r.failures.length,unmeasured:r.unmeasured.length})),failed:failed.length},null,2));
    if(failed.length) process.exitCode=1;
  } finally {await browser.close();}
}
