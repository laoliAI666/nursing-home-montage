// Shared browser/production Canvas layout; native 1080x1920 video first-frame with centered 3:4 (1080x1440, y=240..1680) publish safe zone.
export const BOUNDS={title:{initial:144,min:96,max:158},tags:{initial:58,min:48,max:64},identity:{initial:64,min:48,max:70},brand:{initial:96,min:64,max:102}};
export async function mountCover(canvas,input,onchange=()=>{}) {
 const CREAM='#FFF6DE',INK='#003F46',CORAL='#FF8569',B=BOUNDS;
 const SAFE={x:0,y:240,width:1080,height:1440};
 const SEMANTIC_WORDS=['养老院','老年公寓','养老生活','生活照护','照护服务','服务中心','居住环境','活动空间','院区环境'];
 const state={header:String(input.header_text||''),title:input.title,highlights:input.highlights.join('、'),tags:[...input.labels],tagPreferred:58,brand:input.institution_name,boundName:input.identity.social_media_name};
 canvas.width=1080;canvas.height=1920;
 const ctx=canvas.getContext('2d'),probe=document.createElement('canvas').getContext('2d');
 const font=new FontFace('CoverBlack',`url(${input.font})`,{weight:'900'});await font.load();document.fonts.add(font);
 function image(url){return new Promise((resolve,reject)=>{const im=new Image();im.onload=()=>resolve(im);im.onerror=()=>reject(new Error('图片无法加载'));im.src=url;});}
 const photos=await Promise.all(input.photos.map(p=>image(p.data)));const avatar=await image(input.avatar);
 const background=document.createElement('canvas');background.width=1080;background.height=1920;
 const bc=background.getContext('2d'),low=document.createElement('canvas');low.width=135;low.height=240;const lc=low.getContext('2d'),pixels=lc.createImageData(135,240);
 for(let y=0;y<240;y++)for(let x=0;x<135;x++){const u=x/134,v=y/239,g=Math.exp(-((u-.95)**2/.25+(v-.68)**2/.18)),l=Math.exp(-((u-.15)**2/.4+(v-.18)**2/.12)),i=(y*135+x)*4;pixels.data.set([Math.round(18*g+4*l),Math.round(103+50*g+12*l),Math.round(110+43*g+14*l),255],i);}
 lc.putImageData(pixels,0,0);bc.drawImage(low,0,0,1080,1920);
 const polygon=(c,points,fill)=>{c.beginPath();points.forEach(([x,y],i)=>i?c.lineTo(x,y):c.moveTo(x,y));c.closePath();if(fill){c.fillStyle=fill;c.fill();}};
 // Full 9:16 ambient polygons extend naturally beyond the centered 3:4 safe zone.
 polygon(bc,[[0,0],[340,0],[0,210]],'#39ABA8');
 polygon(bc,[[0,240],[220,240],[0,350]],'rgba(57,171,168,0.45)');
 polygon(bc,[[0,634],[95,674],[318,706],[0,686]],'#78D5CD');
 polygon(bc,[[0,670],[193,710],[0,728]],CORAL);
 polygon(bc,[[470,1920],[1080,1735],[1080,1810]],'#69D4D0');
 polygon(bc,[[0,1845],[420,1920],[0,1920]],'rgba(57,171,168,0.55)');
 const bases={background};let lastLayout;
function metrics(text,em){probe.font=`900 ${em}px CoverBlack`;const m=probe.measureText(text||' ');return {w:Math.max(1,Math.ceil((m.actualBoundingBoxLeft||0)+(m.actualBoundingBoxRight||m.width))),h:Math.max(1,Math.ceil((m.actualBoundingBoxAscent||em*.85)+(m.actualBoundingBoxDescent||em*.1))),left:m.actualBoundingBoxLeft||0,up:m.actualBoundingBoxAscent||em*.85};}
function raster(text,em,color){const m=metrics(text,em),c=document.createElement('canvas');c.width=m.w+4;c.height=m.h+4;const p=c.getContext('2d');p.font=`900 ${em}px CoverBlack`;p.fillStyle=color;p.textBaseline='alphabetic';p.fillText(text,2+m.left,2+m.up);return c;}
function put(text,em,color,x,y,align='left'){if(!text)return;const im=raster(text,em,color);ctx.drawImage(im,x-(align==='center'?im.width/2:0),y);}
function roundPath(x,y,w,h,r){ctx.beginPath();ctx.roundRect(x,y,w,h,Math.min(r,h/2,w/2));}
function card(x,y,w,h,{fill=CREAM,angle=0,stroke=false,tail=false}={}){ctx.save();ctx.translate(x+w/2,y+h/2);ctx.rotate(-angle*Math.PI/180);roundPath(-w/2,-h/2+7,w,h,26);ctx.fillStyle=CORAL;ctx.fill();roundPath(-w/2,-h/2,w,h,26);ctx.fillStyle=fill;ctx.fill();if(stroke){ctx.strokeStyle=CREAM;ctx.lineWidth=7;ctx.stroke();}if(tail){ctx.beginPath();ctx.moveTo(w*.04,h/2-3);ctx.lineTo(w*.12,h/2+15);ctx.lineTo(w*.105,h/2-3);ctx.closePath();ctx.fillStyle=CREAM;ctx.fill();}ctx.restore();}
function sizedFont(lines,min,max,width,height,gap=0){const fits=em=>{const ms=lines.map(t=>metrics(t,em));return ms.every(m=>m.w<=width)&&ms.reduce((a,m)=>a+m.h,0)+gap*(ms.length-1)<=height;};if(!fits(min))return {em:min,fit:false};let lo=min,hi=max;while(lo<hi){const mid=Math.ceil((lo+hi)/2);if(fits(mid))lo=mid;else hi=mid-1;}return {em:lo,fit:true};}
function words(){return state.highlights.split(/[,，、]/).map(s=>s.trim()).filter(Boolean);}
function splitCandidates(text,protect=[]){const chars=Array.from(text),list=[];const protectedWords=[...protect,...SEMANTIC_WORDS];for(let i=1;i<chars.length;i++){const a=chars.slice(0,i).join(''),b=chars.slice(i).join('');if(/^[，。！？、；：）】》,.!?:;]/.test(b))continue;let crossed=false;for(const word of protectedWords){let start=text.indexOf(word);while(start>=0){if(a.length>start&&a.length<start+word.length)crossed=true;start=text.indexOf(word,start+1);}}if(!crossed)list.push([a,b]);}return list;}
function chooseTwo(text,{min,max,width,height,gap=12,protect=[],manual=false}){let candidates;if(manual&&text.includes('\n')){const lines=text.split('\n').map(s=>s.trim());if(lines.length!==2||lines.some(s=>!s))return {lines,em:min,fit:false,reason:'请只保留一次换行，并填写两行内容。'};const joined=lines.join(''),at=lines[0].length;for(const w of protect){const i=joined.indexOf(w);if(i>=0&&at>i&&at<i+w.length)return {lines,em:min,fit:false,reason:'手动换行拆开了高亮词，请调整断行位置。'};}candidates=[lines];}else candidates=splitCandidates(text.replace(/\n/g,''),protect);
 if(!candidates.length)return {lines:[text],em:min,fit:false,reason:'请填写足够分成两行的标题，并保留高亮词完整。'};
 let best;for(const lines of candidates){const r=sizedFont(lines,min,max,width,height,gap);const widths=lines.map(t=>metrics(t,r.em).w);const score=r.em*100-(Math.abs(widths[0]-widths[1])/width)*12;const item={...r,lines,score};if(!best||(item.fit&&!best.fit)||(item.fit===best.fit&&score>best.score))best=item;}return best;
}
function titleLayout(){const text=state.title.trim();const r=chooseTwo(text,{...B.title,width:950,height:286,gap:12,protect:words(),manual:true});const missing=words().filter(w=>!text.replace(/\n/g,'').includes(w));return {...r,error:!text?'请填写主标题。':missing.length?`高亮词“${missing.join('、')}”不在标题中，请修改高亮词或清空。`:!r.fit?(r.reason||'主标题在 96px 下仍放不进两行，请改短或调整排版边界。'):null};}
function tagsLayout(){let em=Math.min(B.tags.max,Math.max(B.tags.min,state.tagPreferred));while(em>B.tags.min&&state.tags.some(t=>metrics(t,em).w+44>324))em--;const ok=state.tags.every(t=>t.trim()&&metrics(t,em).w+44<=324);const h=Math.max(76,...state.tags.map(t=>metrics(t,em).h+24));const cards=state.tags.map(t=>({w:Math.max(140,Math.min(324,metrics(t,em).w+44)),h}));return {em,cards,fit:ok,error:ok?null:'标签在共用 48px 下仍过长，或有空值；请改短文字。三个标签不会各自缩成不同字号。'};}
function brandLayout(){const text=state.brand.trim();const single=sizedFont([text],B.brand.min,B.brand.max,920,96);let r={...single,lines:[text]};if(!single.fit)r=chooseTwo(text,{min:B.brand.min,max:82,width:920,height:156,gap:10});const ms=r.lines.map(t=>metrics(t,r.em));const h=Math.max(122,Math.min(186,ms.reduce((a,m)=>a+m.h,0)+(ms.length-1)*10+30));const w=Math.max(640,Math.min(1000,Math.max(...ms.map(m=>m.w))+80));return {...r,w,h,x:(1080-w)/2,y:1656-h,error:!text?'请填写机构完整名称。':!r.fit?'完整院名达到 64px 仍放不下，请扩大布局边界；完整名称不会被截断。':null};}
function identityLayout(brand){const text=state.boundName.trim();let r={...sizedFont([text],B.identity.min,B.identity.max,564,80),lines:[text]};if(!r.fit)r=chooseTwo(text,{min:B.identity.min,max:62,width:564,height:112,gap:6});const ms=r.lines.map(t=>metrics(t,r.em));const h=Math.max(106,Math.min(136,ms.reduce((a,m)=>a+m.h,0)+(ms.length-1)*6+22));const w=Math.max(460,Math.min(600,Math.max(...ms.map(m=>m.w))+56));const y=Math.min(1414,brand.y+6-h);return {...r,w,h,x:177,y,error:!text?'缺少与数字人绑定的社交媒体名，请先指定并确认。':!r.fit?'绑定名在字号下限仍放不下，需要调整身份区布局；不会截断真实署名。':null};}
function layout(){const title=titleLayout(),tags=tagsLayout(),brand=brandLayout(),identity=identityLayout(brand);const positions=[[44,1002],[1060-tags.cards[1].w,728],[44,Math.min(1356,identity.y-18-tags.cards[2].h)]];return {title,tags,brand,identity,positions,safe3x4:SAFE,errors:[title.error,tags.error,identity.error,brand.error].filter(Boolean)};}
function richLine(text,em,centerX,y){const ws=words().sort((a,b)=>b.length-a.length);const runs=[];let i=0;while(i<text.length){const hit=ws.find(w=>text.startsWith(w,i));if(hit){runs.push({text:hit,color:CORAL});i+=hit.length;}else{const ch=Array.from(text.slice(i))[0];if(runs.length&&runs[runs.length-1].color===CREAM)runs[runs.length-1].text+=ch;else runs.push({text:ch,color:CREAM});i+=ch.length;}}
 // Advance widths keep highlight runs on the same baseline and at the same font size.
 probe.font=`900 ${em}px CoverBlack`;const widths=runs.map(r=>probe.measureText(r.text).width);const full=metrics(text,em);let x=centerX-full.w/2+full.left;ctx.font=`900 ${em}px CoverBlack`;ctx.textBaseline='alphabetic';runs.forEach((r,n)=>{ctx.fillStyle=r.color;ctx.fillText(r.text,x,y+full.up);x+=widths[n];});
}
function drawTitle(r){if(r.error){put('主标题待调整',64,CORAL,540,460,'center');return;}const heights=r.lines.map(t=>metrics(t,r.em).h);let y=372+(286-heights.reduce((a,b)=>a+b,0)-12)/2;r.lines.forEach((t,i)=>{richLine(t,r.em,540,y);y+=heights[i]+12;});}
function drawTag(text,r,pos,em,angle,blank){card(pos[0],pos[1],r.w,r.h,{angle});if(blank)return;ctx.save();ctx.translate(pos[0]+r.w/2,pos[1]+r.h/2);ctx.rotate(-angle*Math.PI/180);put(text,em,INK,0,-metrics(text,em).h/2,'center');ctx.restore();}
function drawName(r,blank){card(r.x,r.y,r.w,r.h);if(blank)return;if(r.error){put('完整院名待调整',56,INK,540,r.y+36,'center');return;}const heights=r.lines.map(t=>metrics(t,r.em).h);let y=r.y+(r.h-heights.reduce((a,b)=>a+b,0)-(r.lines.length-1)*10)/2;r.lines.forEach((t,i)=>{put(t,r.em,INK,540,y,'center');y+=heights[i]+10;});}
function drawIdentity(r,blank){card(r.x,r.y,r.w,r.h,{fill:CORAL,angle:3,stroke:true,tail:true});if(blank)return;const lines=r.error?['待指定社交媒体名']:r.lines,em=r.error?46:r.em;const hs=lines.map(t=>metrics(t,em).h);ctx.save();ctx.translate(r.x+r.w/2,r.y+r.h/2);ctx.rotate(-3*Math.PI/180);let y=-(hs.reduce((a,b)=>a+b,0)+(lines.length-1)*6)/2;lines.forEach((t,i)=>{put(t,em,CREAM,0,y,'center');y+=hs[i]+6;});ctx.restore();}
function footerFade(brand){const start=Math.round(brand.y-28),end=Math.round(brand.y+18);ctx.save();for(let y=start;y<end;y++){const t=(y-start)/(end-start);ctx.globalAlpha=t*t*(3-2*t);ctx.drawImage(bases.background,0,y,1080,1,0,y,1080,1);}ctx.globalAlpha=1;ctx.drawImage(bases.background,0,end,1080,1920-end,0,end,1080,1920-end);ctx.restore();}

 function paintPhoto(i,points){
   const spec=input.photos[i],im=photos[i],crop=spec.crop||[0,0,1,1],focus=spec.focus||[.5,.5];
   const xs=points.map(p=>p[0]),ys=points.map(p=>p[1]),x=Math.min(...xs),y=Math.min(...ys),w=Math.max(...xs)-x,h=Math.max(...ys)-y;
   const cw=(crop[2]-crop[0])*im.width,ch=(crop[3]-crop[1])*im.height,scale=Math.max(w/cw,h/ch),sw=w/scale,sh=h/scale;
   ctx.save();polygon(ctx,points);ctx.clip();ctx.drawImage(im,crop[0]*im.width+(cw-sw)*focus[0],crop[1]*im.height+(ch-sh)*focus[1],sw,sh,x,y,w,h);ctx.restore();
   polygon(ctx,points);ctx.strokeStyle=CREAM;ctx.lineWidth=7;ctx.lineJoin='round';ctx.stroke();
 }
 function resolveSafeAvatarBox(brandY){
   const maxW=640,maxH=820;
   const scale=Math.min(maxW/avatar.width,maxH/avatar.height);
   const w=Math.round(avatar.width*scale),h=Math.round(avatar.height*scale);
   const anchorBottom=Math.min(1590,brandY+38);
   return [1054-w,anchorBottom-h,w,h];
 }
 function render(){
   const l=layout();lastLayout=l;ctx.drawImage(background,0,0);
   paintPhoto(0,[[0,708],[694,668],[601,1084],[0,1114]]);paintPhoto(1,[[700,692],[1080,642],[1080,1040],[600,1102]]);paintPhoto(2,[[0,1118],[606,1084],[526,1534],[0,1564]]);
   ctx.save();ctx.beginPath();ctx.rect(0,0,1080,l.brand.y+34);ctx.clip();
   ctx.shadowColor=CREAM;ctx.shadowBlur=0;ctx.shadowOffsetX=0;ctx.shadowOffsetY=0;
   // Alpha-silhouette dilation produces the outline without changing face pixels.
   const mask=document.createElement('canvas');mask.width=avatar.width;mask.height=avatar.height;const mc=mask.getContext('2d');mc.drawImage(avatar,0,0);mc.globalCompositeOperation='source-in';mc.fillStyle=CREAM;mc.fillRect(0,0,mask.width,mask.height);
   const av=resolveSafeAvatarBox(l.brand.y);for(let a=0;a<Math.PI*2;a+=Math.PI/12)ctx.drawImage(mask,av[0]+Math.cos(a)*4,av[1]+Math.sin(a)*4,av[2],av[3]);ctx.drawImage(avatar,...av);ctx.restore();
   const header=String(state.header??input.header_text??'').trim(),fit=header?sizedFont([header],48,58,660,68):{em:48,fit:false},em=fit.em,w=Math.max(520,Math.min(760,metrics(header||' ',em).w+96));card(88,266,w,88);polygon(ctx,[[76,282],[132,310],[70,342]],CORAL);put(header||'顶部头标待填写',em,header?INK:CORAL,88+w/2,266+(88-metrics(header||'顶部头标待填写',em).h)/2,'center');
   footerFade(l.brand);drawTitle(l.title);for(let i=0;i<3;i++)drawTag(state.tags[i],l.tags.cards[i],l.positions[i],l.tags.em,i?4:3,false);drawIdentity(l.identity,false);drawName(l.brand,false);
   if(!header)l.errors.push('请填写封面顶部头标。');
   else if(!fit.fit)l.errors.push('顶部头标过长，请精简文字。');
   canvas.dataset.ready=String(!l.errors.length);canvas.dataset.labelFontSizes=[l.tags.em,l.tags.em,l.tags.em].join(',');onchange(l);return l;
 }
 const originalTitle = state.title;
 let titleAdjustment;
 if (input.automaticTitleFallback && titleLayout().error) {
   state.title = originalTitle.replace(/\n/g, '');
   if (titleLayout().error) state.highlights = '';
   if (titleLayout().error) state.title = input.automaticTitleFallback;
   if (titleLayout().error) state.title = '养老机构实地探访';
   if (!titleLayout().error) titleAdjustment = {original:originalTitle, resolved:state.title};
 }
 const originalTags = [...state.tags];
 let tagAdjustment;
 if (input.automaticTitleFallback && tagsLayout().error) {
   const fitTag = raw => {
     let t = String(raw || '').trim();
     if (!t) return '院内实景';
     if (metrics(t, B.tags.min).w + 44 <= 324) return t;
     t = t.replace(/^(?:院内|院区|机构|专属|花园式|无障碍|适老化|多功能)/, '') || t;
     while (t.length > 2 && metrics(t, B.tags.min).w + 44 > 324) t = t.slice(0, -1);
     return t;
   };
   state.tags = originalTags.map(fitTag);
   if (!tagsLayout().error) tagAdjustment = {original:originalTags, resolved:[...state.tags]};
 }
 render();
 return {ready:true,report:()=>({...lastLayout,identity:{...input.identity},institution_name:state.brand,header_text:String(state.header??input.header_text??'').trim(),title_text:state.title,title_highlights:words(),titleAdjustment,tagAdjustment,label_texts:[...state.tags],safe3x4:SAFE,imageGenerationUsed:false}),png:()=>{if(lastLayout.errors.length)throw new Error(lastLayout.errors.join('; '));return canvas.toDataURL('image/png');},
 set:patch=>{if(patch&&'header_text' in patch&&!('header' in patch))state.header=String(patch.header_text??'');Object.assign(state,patch);return render();},replacePhoto:async(i,url)=>{photos[i]=await image(url);input.photos[i]={data:url};return render();}};
}
