/** 使用浏览器渲染实测颜色；截图保留真实渐变、祖先透明度与遮挡。 */
import { inflateSync } from 'node:zlib';
import { mkdir, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';

export const THEME_KEY = 'novel-os.theme.v1';
export async function assertTheme(page, expected) {
  const state = await page.evaluate(() => {
    const root = getComputedStyle(document.documentElement), body = getComputedStyle(document.body);
    const sheet = document.querySelector('.cm-content');
    return { theme: document.documentElement.dataset.theme, storedTheme: localStorage.getItem('novel-os.theme.v1'),
      colorScheme: root.colorScheme, page: root.getPropertyValue('--page').trim(),
      ink: root.getPropertyValue('--ink-1').trim(), bodyBackground: body.backgroundColor,
      bodyColor: body.color, sheetColor: sheet ? getComputedStyle(sheet).color : null,
      sheetBackground: root.getPropertyValue('--sheet-bg').trim() };
  });
  if (state.theme !== expected || state.storedTheme !== expected || state.colorScheme !== expected) {
    throw new Error(`实际主题与目标不符：${JSON.stringify({ expected, ...state })}`);
  }
  const rgb = state.bodyBackground.match(/[\d.]+/g)?.slice(0, 3).map(Number);
  if (!rgb || (expected === 'light' ? Math.min(...rgb) < 160 : Math.max(...rgb) > 100)) {
    throw new Error(`主题属性已设置，但页面背景未正确切换：${JSON.stringify(state)}`);
  }
  return state;
}
export async function setTheme(page, theme) {
  await page.evaluate(({ key, theme }) => localStorage.setItem(key, theme), { key: THEME_KEY, theme });
  await page.reload();
  await page.waitForFunction(theme => document.documentElement.dataset.theme === theme, theme);
  return assertTheme(page, theme);
}

/** PNG 截图只解无损 RGB/RGBA 像素，不依赖额外图像包。 */
function pngPixels(buffer) {
  const chunks = []; let width, height, channels;
  for (let pos = 8; pos < buffer.length;) {
    const length = buffer.readUInt32BE(pos), type = buffer.toString('ascii', pos + 4, pos + 8);
    const data = buffer.subarray(pos + 8, pos + 8 + length);
    if (type === 'IHDR') {
      width = data.readUInt32BE(0); height = data.readUInt32BE(4);
      if (data[8] !== 8 || ![2, 6].includes(data[9]) || data[12] !== 0) throw new Error('截图 PNG 编码不受支持，停止取数。');
      channels = data[9] === 2 ? 3 : 4;
    }
    if (type === 'IDAT') chunks.push(data);
    pos += length + 12;
  }
  const raw = inflateSync(Buffer.concat(chunks)), stride = width * channels;
  const pixels = Buffer.alloc(height * stride); let at = 0;
  const paeth = (a,b,c) => { const p=a+b-c, pa=Math.abs(p-a),pb=Math.abs(p-b),pc=Math.abs(p-c); return pa<=pb&&pa<=pc?a:pb<=pc?b:c; };
  for (let y=0;y<height;y++) {
    const filter=raw[at++];
    for(let x=0;x<stride;x++) {
      const a=x>=channels?pixels[y*stride+x-channels]:0,b=y?pixels[(y-1)*stride+x]:0,c=y&&x>=channels?pixels[(y-1)*stride+x-channels]:0;
      if (filter>4) throw new Error('未知 PNG 行过滤器。');
      pixels[y*stride+x]=(raw[at++]+[0,a,b,Math.floor((a+b)/2),paeth(a,b,c)][filter])&255;
    }
  }
  return { width,height, at(x,y) { const i=(Math.floor(y)*width+Math.floor(x))*channels; return [...pixels.subarray(i,i+3)]; } };
}
const luminance = rgb => rgb.map(v=>v/255).map(v=>v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4).reduce((sum,v,i)=>sum+v*[0.2126,0.7152,0.0722][i],0);
const contrast = (a,b) => {const x=luminance(a),y=luminance(b);return (Math.max(x,y)+0.05)/(Math.min(x,y)+0.05);};

export async function captureEvidence(page, { theme, name, directory, contrastCheck = true, attempt = 0 }) {
  const actual = await assertTheme(page, theme);
  await mkdir(directory,{recursive:true});
  await page.evaluate(() => { window.__uiBeforeProbeStyle = new WeakMap([...document.querySelectorAll('*')].map(el => [el, el.getAttribute('style')])); });
  const shot = await page.screenshot({ caret: 'initial' });
  await writeFile(`${directory}/${name}.png`,shot);
  const layout = await page.evaluate(() => ({ width:innerWidth,height:innerHeight,
    overflow:document.documentElement.scrollWidth>innerWidth,
    proseY:document.querySelector('.cm-content')?.getBoundingClientRect().top ?? null,
    navigation:[...document.querySelectorAll('.nav-rail button')].map(el=>({label:el.textContent,rect:el.getBoundingClientRect().toJSON()})),
  }));
  const result={name,actual,layout,contrastChecked:contrastCheck,sha256:createHash('sha256').update(shot).digest('hex'),samples:[],failures:[],unmeasured:[]};
  if (!contrastCheck) {
    await page.evaluate(()=>{delete window.__uiBeforeProbeStyle;});
    await writeFile(`${directory}/${name}.json`,JSON.stringify(result,null,2));
    return result;
  }
  const inventory=await page.evaluate(() => {
    const samples=[],unmeasured=[]; const elements=[];
    const modal=[...document.querySelectorAll('[aria-modal="true"]')].filter(el=>el.getBoundingClientRect().height>0).at(-1);
    const root=modal ?? document.body;
    for (const el of [root,...root.querySelectorAll('*')]) {
      if (['SCRIPT','STYLE','OPTION','SVG','PATH'].includes(el.tagName)) continue;
      const nodes=[...el.childNodes].filter(n=>n.nodeType===Node.TEXT_NODE&&n.textContent.trim());
      if (!nodes.length) continue;
      const cs=getComputedStyle(el); let hidden=false,depth=0;
      for(let p=el;p;p=p.parentElement) {depth++;const s=getComputedStyle(p);if(s.display==='none'||s.visibility!=='visible'||Number(s.opacity)===0||p.hidden){hidden=true;break;}}
      if(hidden) continue;
      const points=[];
      for(const node of nodes) {
        const range=document.createRange();range.selectNodeContents(node);
        for(const r of range.getClientRects()) {
          const left=Math.max(0,r.left),right=Math.min(innerWidth,r.right),top=Math.max(0,r.top),bottom=Math.min(innerHeight,r.bottom);
          if(right-left<2||bottom-top<2) continue;
          for(const fraction of [.2,.5,.8]) {
            const x=left+(right-left)*fraction,y=top+(bottom-top)/2;
            // 下层内容、滚出容器的文字和被模态遮罩压住的页面不能计入当前可见样本。
            if(document.elementFromPoint(x,y)!==el) continue;
            points.push({x,y});
          }
        }
      }
      if(!points.length) continue;
      const label=nodes.map(n=>n.textContent.trim()).join(' ').slice(0,100);
      const fill=cs.webkitTextFillColor || cs.color;
      if(fill==='transparent'||fill==='rgba(0, 0, 0, 0)'||cs.backgroundClip==='text') {
        unmeasured.push({text:label,reason:'文字自身使用透明填色或背景裁切，需专门像素验收'});continue;
      }
      const index=elements.length;
      elements.push({el,style:window.__uiBeforeProbeStyle.get(el) ?? null,fill,depth,rect:el.getBoundingClientRect().toJSON()});
      samples.push({index,text:label,originalStyle:window.__uiBeforeProbeStyle.get(el) ?? null,selector:el.tagName.toLowerCase()+'.'+String(el.className),fontSize:parseFloat(cs.fontSize),fontWeight:Number(cs.fontWeight),depth,points,
        disabled:el.matches(':disabled')||!!el.closest('[aria-disabled="true"]')});
    }
    const mask=document.createElement('style');mask.dataset.uiContrastProbe='';
    mask.textContent='* { -webkit-text-fill-color: transparent !important; text-shadow: none !important; caret-color: transparent !important; transition: none !important; animation-play-state: paused !important; }';
    document.head.append(mask);
    window.__uiContrastProbe={elements,mask};
    return {samples,unmeasured};
  });
  let invalidated = false;
  try {
    const backdrop=pngPixels(await page.screenshot({caret:'initial'}));
    const scale=backdrop.width/layout.width;
    for(const depth of [...new Set(inventory.samples.map(s=>s.depth))]) {
      // 同一深度的元素互不包含，着色不会污染子元素的透明背景。
      await page.evaluate(depth=>{for(const item of window.__uiContrastProbe.elements) if(item.depth===depth) item.el.style.setProperty('box-shadow',`inset 0 0 0 100000px ${item.fill}`,'important');},depth);
      const foreground=pngPixels(await page.screenshot({caret:'initial'}));
      const stable = await page.evaluate(depth=>window.__uiContrastProbe.elements.map((item,index)=>{
        const r=item.el.getBoundingClientRect();
        return item.depth===depth&&item.el.isConnected&&Math.abs(r.x-item.rect.x)<.5&&Math.abs(r.y-item.rect.y)<.5 ? index : -1;
      }).filter(index=>index>=0),depth);
      for(const sample of inventory.samples.filter(s=>s.depth===depth)) {
        if(!stable.includes(sample.index)){invalidated=true;continue;}
        const measured=sample.points.map(p=>({background:backdrop.at(p.x*scale,p.y*scale),foreground:foreground.at(p.x*scale,p.y*scale)}));
        const ratios=measured.map(p=>contrast(p.background,p.foreground));
        const need=sample.fontSize>=24||(sample.fontSize>=18.6667&&sample.fontWeight>=700)?3:4.5;
        const record={...sample,points:undefined,ratio:Math.min(...ratios),need,colors:measured};
        result.samples.push(record);
        if(record.ratio<need) result.failures.push(record);
      }
      await page.evaluate(depth=>{for(const item of window.__uiContrastProbe.elements) if(item.depth===depth) {if(item.style===null)item.el.removeAttribute('style');else item.el.setAttribute('style',item.style);}},depth);
    }
    result.unmeasured=inventory.unmeasured;
  } finally {
    await page.evaluate(()=>{
      window.__uiContrastProbe.mask.remove();
      for(const item of window.__uiContrastProbe.elements){
        item.el.style.cssText=item.style??'';
        if(item.style===null){
          item.el.removeAttribute('style');
          // Chromium 在清空 CSSOM 后可能延迟序列化空 style；读回后再移除，保留原始属性状态。
          item.el.getAttribute('style');item.el.removeAttribute('style');
        }else item.el.setAttribute('style',item.style);
      }
      delete window.__uiContrastProbe;delete window.__uiBeforeProbeStyle;
    });
  }
  if(invalidated) {
    if(attempt>=2) throw new Error('取数期间页面结构持续变化，未把失效节点记作通过或对比度缺陷。');
    await page.waitForTimeout(200);
    return captureEvidence(page,{theme,name,directory,contrastCheck,attempt:attempt+1});
  }
  await writeFile(`${directory}/${name}.json`,JSON.stringify(result,null,2));
  return result;
}
