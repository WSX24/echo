"use strict";
const $=id=>document.getElementById(id);
const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!=null)n.textContent=text;if(cls)n.className=cls;return n};
const say=t=>$("status").textContent=t;
const uid=()=>crypto.randomUUID();
const local=d=>new Date(+d-d.getTimezoneOffset()*60000).toISOString().slice(0,19);
function iso(value){
 const d=new Date(value),off=-d.getTimezoneOffset(),pad=n=>String(n).padStart(2,"0");
 return local(d)+(off<0?"-":"+")+pad(Math.floor(Math.abs(off)/60))+":"+pad(Math.abs(off)%60);
}
const libs=[],pictures=new Map(),clips=new Map(),selected=new Set();
let lib,output,speech,rec,active=false;
function image(id){const n=el("img");n.src=pictures.get(id).url;n.alt=pictures.get(id).name;return n}
function btn(text,fn){let b=el("button",text);b.onclick=fn;return b}
function invalidate(){
 output=null;$("save").disabled=true;$("results").hidden=true;
 $("journal").replaceChildren(el("div","绑定照片和原话后，点击生成日志。","blank"));
}
function clearClip(){
 if($("player").src)URL.revokeObjectURL($("player").src);
 $("player").removeAttribute("src");$("player").hidden=$("stamps").hidden=true;
 speech=null;$("words").value="";$("date").value=local(new Date());
}
function switchTo(item){
 lib=item;selected.clear();clearClip();invalidate();
 $("title").value=lib.name;
 $("libs").replaceChildren(...libs.map(l=>new Option(l.name,l.id)));$("libs").value=lib.id;
 draw();say("当前库 · "+lib.name+"　刷新会清空所有库，请及时导出。");
}
function create(name){let item={id:uid(),name,assets:[],voices:[]};libs.push(item);switchTo(item)}
function draw(){
 $("count").textContent=selected.size+" / "+lib.assets.length+" 张已选";
 const grid=$("photos");grid.replaceChildren();
 if(!lib.assets.length)grid.append(el("div","导入几张照片，或点「试用示例」体验自动选图。","blank"));
 for(const p of lib.assets){
  const box=el("div",null,"tile"),label=el("label"),check=el("input"),info=pictures.get(p.id);
  box.id=p.id;check.type="checkbox";check.checked=selected.has(p.id);
  check.onchange=()=>{if(check.checked)selected.add(p.id);else selected.delete(p.id);$("count").textContent=selected.size+" / "+lib.assets.length+" 张已选"};
  label.append(image(p.id),check,info.name);
  const date=el("input");date.type="datetime-local";date.step=1;date.value=p.captured_at.slice(0,19);
  date.onchange=()=>{if(!date.value){date.value=p.captured_at.slice(0,19);return}p.captured_at=iso(date.value);invalidate()};
  const remove=btn("移除",()=>{
   if(lib.voices.some(v=>v.asset_ids.includes(p.id)))return say("请先移除该照片关联的原话。");
   URL.revokeObjectURL(info.url);pictures.delete(p.id);selected.delete(p.id);
   lib.assets=lib.assets.filter(a=>a!==p);invalidate();draw();
  });
  let line=el("div",p.quality?"质量 "+(100*p.quality).toFixed(1)+" / 100":"质量过低 · 排除","row");
  line.append(remove);box.append(label,line,date);grid.append(box);
 }
 $("voices").replaceChildren();
 lib.voices.forEach((v,i)=>{
  const row=el("div",(i+1)+" · "+v.clean_text+"　("+v.asset_ids.length+" 张)","row");
  row.append(btn("查看绑定",()=>{selected.clear();v.asset_ids.forEach(id=>selected.add(id));draw()}),
  btn("移除",()=>{lib.voices.splice(i,1);clips.delete(v.id);invalidate();draw()}));$("voices").append(row);
 });
}
async function api(route,data){
 const res=await fetch("/"+route,{method:"POST",headers:{"X-Echo-Lab":"1"},body:data instanceof Blob?data:JSON.stringify(data)});
 const obj=await res.json();if(!res.ok)throw Error(obj.error);return obj;
}
async function run(fn){
 if(active)return;active=true;
 const sections=[...document.querySelectorAll("main > :not(#status)")];sections.forEach(s=>s.inert=true);
 try{await fn()}catch(e){say("操作未完成 · "+e.message)}
 finally{active=false;sections.forEach(s=>s.inert=false)}
}
async function addPhoto(file,date){
 const result=await api("photo",file);
 if(lib.assets.some(p=>p.fingerprint===result.fingerprint))return false;
 const id=uid();lib.assets.push({id,captured_at:iso(date),...result});
 pictures.set(id,{name:file.name,url:URL.createObjectURL(file)});selected.add(id);invalidate();draw();return true;
}
$("add").onclick=()=>$("files").click();
$("files").onchange=()=>run(async()=>{
 const files=[...$("files").files];$("files").value="";let n=0,failed=0;
 for(const f of files){say("评分并提取图像特征 · "+f.name+"（首次加载模型请稍候）");try{if(await addPhoto(f,local(new Date(f.lastModified))))n++}catch{failed++}}
 say("已导入 "+n+" 张 · 重复跳过 "+(files.length-n-failed)+" 张 · 失败 "+failed+" 张");
});
$("all").onclick=()=>{if(selected.size===lib.assets.length)selected.clear();else lib.assets.forEach(p=>selected.add(p.id));draw()};
$("create").onclick=()=>{const name=prompt("新库名称（1–20 字）")?.trim();if(name&&name.length<=20)create(name);else if(name)say("库名最多 20 字")};
$("libs").onchange=e=>switchTo(libs.find(l=>l.id===e.target.value));
$("title").onchange=e=>{e.target.value=lib.name=e.target.value.trim()||lib.name;$("libs").selectedOptions[0].text=lib.name;invalidate()};
function bind(text,source,date,ids){
 if(!ids.length||!text||!date)return say("请先勾选照片，填写原话和时间。");
 const v={id:uid(),recorded_at:iso(date),asset_ids:ids,binding_source:source,clean_text:text};
 lib.voices.push(v);if(speech)clips.set(v.id,speech);
 clearClip();selected.clear();invalidate();draw();say("绑定成功 · 现在可以生成日志，也可以继续添加原话。");
}
$("bind").onclick=()=>bind($("words").value.trim(),$("binding").value,$("date").value,[...selected]);
async function generate(){
 say("正在选图…");output=await api("generate",lib);
 const j=output.journal,node=$("journal");
 node.replaceChildren(el("h3",j.title),el("small",j.photo_count+" 张照片 · "+j.voice_count+" 条原话 · "+(lib.voices.length-j.voice_count)+" 条未入选"));
 for(const d of j.days){
  node.append(el("h4",d.date));
  let primary=null;
  for(const e of d.entries){
   const quote=el("blockquote",e.text);
   quote.dataset.voiceId=e.voice_id;
   const textFirst=e.layout==="text";
   if(textFirst && primary && primary.time===e.time && primary.asset_ids[0]===e.asset_ids[0]){
    node.append(quote);
    continue;
   }
   primary=e;
   const holder=el("div",null,e.layout==="split"?"pair":"");
   e.asset_ids.forEach(id=>holder.append(image(id)));
   const time=el("time",e.time);
   if(textFirst) node.append(time,quote,holder);
   else node.append(holder,time,quote);
  }
 }
 const info=el("details");info.open=true;info.append(el("summary","选图明细"),el("p","主选分由时间、质量、多样性和可用的语义分组成。语义分在同组内比较，最高 0.2，不能当成匹配概率。补选时会重新计算多样性。"));
 for(const r of output.diagnostics){
  let idx=lib.voices.findIndex(v=>v.id===r.voice)+1;
  const semantic=r.cosine==null?"基础模式（未加载图像特征）":"语义 +"+r.semantic_points.toFixed(3)+" · 余弦 "+r.cosine.toFixed(3);
  const phase=(label,n)=>n==null?"":n<0?" · "+label+"时已占用或近似":" · "+label+"分 "+n.toFixed(3);
  info.append(el("div","原话 "+idx+" · "+pictures.get(r.photo).name+"　"+(r.selected?"✓ 入选":"未入选")+" · "+(r.quality?semantic+phase("主选",r.primary)+phase("补选",r.secondary):"质量过低")+(r.similar.length?" · 相似于 "+r.similar.map(id=>pictures.get(id).name).join("、"):""),"row"));
 }
 node.append(info);$("save").disabled=false;say("日志已生成 · 这是 P4 数据预览，正式长图由 P3 渲染。");
}
$("generate").onclick=()=>run(generate);
function download(name,data){let a=el("a");a.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));a.download=name+".json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),3000)}
$("save").onclick=()=>download("journal",output.journal);
$("export").onclick=()=>download("echo-report",{library:lib,files:Object.fromEntries(lib.assets.map(a=>[a.id,pictures.get(a.id).name])),asr:Object.fromEntries(lib.voices.filter(v=>clips.has(v.id)).map(v=>[v.id,clips.get(v.id)])),output});
$("search").onclick=()=>run(async()=>{
 const query=$("query").value.trim();if(!query)return say("请先输入关键词");
 const rows=await api("search",{libraries:libs,query}),all=rows.flatMap(r=>[r,...r.folded]);
 $("results").hidden=false;$("stats").textContent=all.length+" 张 · "+new Set(all.map(r=>r.library_id)).size+" 个库";
 const hits=$("hits");hits.replaceChildren();
 if(!rows.length)hits.append(el("p","没有找到相关记忆"));
 function card(r){
  const b=btn("",()=>{switchTo(libs.find(l=>l.id===r.library_id));selected.add(r.asset_id);draw();$(r.asset_id).scrollIntoView({block:"center"})});
  b.className="hit";b.append(image(r.asset_id));let t=r.clean_text,i=t.toLowerCase().indexOf(query.toLowerCase());
  if(i<0)b.append(t);else b.append(t.slice(0,i),el("mark",t.slice(i,i+query.length)),t.slice(i+query.length));
  b.append(el("br"),el("small",r.library_name+" · "+r.date));hits.append(b);
 }
 for(const r of rows){card(r);if(r.folded.length){let more=btn("展开另 "+r.folded.length+" 张",()=>{r.folded.forEach(card);more.remove()});hits.append(more)}}
 $("results").scrollIntoView({block:"center"});say("点击搜索结果可定位照片。");
});
$("query").onkeydown=e=>{if(e.key==="Enter"&&!e.isComposing)$("search").click()};
async function wav(blob){
 if(blob.size>50*1024**2)throw Error("音频请控制在 50 MiB 以内");
 const decoded=await new OfflineAudioContext(1,1,16000).decodeAudioData(await blob.arrayBuffer());
 const ctx=new OfflineAudioContext(1,decoded.length,16000),src=ctx.createBufferSource();
 src.buffer=decoded;src.connect(ctx.destination);src.start();
 const data=(await ctx.startRendering()).getChannelData(0);
 const buf=new ArrayBuffer(44+2*data.length),v=new DataView(buf);
 const str=(pos,s)=>[...s].forEach((c,i)=>v.setUint8(i+pos,c.charCodeAt(0)));
 const u=(i,n)=>v.setUint32(i,n,true);
 str(0,"RIFF");u(4,buf.byteLength-8);str(8,"WAVEfmt ");u(16,16);v.setUint16(20,1,true);v.setUint16(22,1,true);
 u(24,16000);u(28,32000);v.setUint16(32,2,true);v.setUint16(34,16,true);str(36,"data");u(40,data.length*2);
 data.forEach((f,i)=>v.setInt16(44+2*i,Math.max(-32768,Math.min(32767,f*32768)),true));
 return new Blob([buf],{type:"audio/wav"});
}
async function audio(blob){
 clearClip();say("正在本机转写 · 首次加载模型可能需要一两分钟…");
 const file=await wav(blob),player=$("player");player.src=URL.createObjectURL(file);player.hidden=false;
 speech=await api("audio",file);$("words").value=speech.clean_text;
 const tokens=[...speech.clean_text].filter(c=>/[\p{L}\p{N}]/u.test(c));
 $("times").replaceChildren();$("stamps").hidden=!speech.timestamps_ms.length;
 speech.timestamps_ms.forEach(([a,b],i)=>{
  const label=tokens.length===speech.timestamps_ms.length?tokens[i]:"#"+(i+1);
  $("times").append(btn(label+" "+a+"–"+b+" ms",()=>{player.currentTime=a/1000;player.play()}));
 });
 say(speech.clean_text?"转写完成 · "+speech.timestamps_ms.length+" 组时间戳，点击时间可跳转播放。":"未识别到人声，可重新录音或手填原话。");
}
$("audio").onclick=()=>$("sound").click();
$("sound").onchange=e=>{const file=e.target.files[0];e.target.value="";if(file)run(()=>audio(file))};
$("sample").onclick=()=>run(async()=>{const response=await fetch("/demo.wav");if(!response.ok)throw Error("本机缺少示例录音，请导入音频");await audio(await response.blob())});
$("record").onclick=async()=>{
 if(rec?.state==="recording"){rec.stop();return}
 let stream;
 try{
  stream=await navigator.mediaDevices.getUserMedia({audio:true});
  rec=new MediaRecorder(stream);const chunks=[];rec.ondataavailable=e=>chunks.push(e.data);
  rec.onstop=()=>{
   stream.getTracks().forEach(t=>t.stop());$("record").textContent="● 开始录音";
   document.querySelectorAll("[data-locked]").forEach(n=>{n.disabled=false;delete n.dataset.locked});
   run(()=>audio(new Blob(chunks,{type:rec.mimeType})));
  };
  rec.start();$("record").textContent="■ 停止并转写";
  document.querySelectorAll("button:enabled,input:enabled,select:enabled,textarea:enabled").forEach(n=>{if(n!==$("record")){n.dataset.locked="1";n.disabled=true}});
  say("录音中… 说完后请点击停止。");
 }catch{stream?.getTracks().forEach(t=>t.stop());say("无法录音，请检查浏览器麦克风权限，或导入音频。")}
};
$("demo").onclick=()=>run(async()=>{
 create("山海手记 · 示例");say("正在分析三张合成测试图…");
 const titles=["落日","远山","夜色"],colors=[["#ff875b","#ffe19b","#713c31"],["#91cedc","#fff5d1","#215555"],["#142347","#9892bd","#151733"]];
 for(let i=0;i<3;i++){
  const canvas=el("canvas");canvas.width=720;canvas.height=450;const c=canvas.getContext("2d"),g=c.createLinearGradient(0,0,0,370);
  g.addColorStop(0,colors[i][0]);g.addColorStop(1,colors[i][1]);c.fillStyle=g;c.fillRect(0,0,720,450);
  c.fillStyle="#fff6c7";c.beginPath();c.arc([470,150,352][i],[190,115,86][i],i===2?30:65,0,7);c.fill();
  for(let k=0;k<4;k++){
   c.fillStyle=colors[i][2];c.globalAlpha=.28+.23*k;c.beginPath();c.moveTo(0,450);
   for(let x=0;x<=720;x+=3)c.lineTo(x,195+58*k+44*Math.sin(x/110+i*2+k)+24*Math.cos(x/42+i*k)+6*Math.sin(x/3));
   c.lineTo(720,450);c.fill();
  }
  const file=new File([await new Promise(done=>canvas.toBlob(done))],titles[i]+".png",{type:"image/png"});
  await addPhoto(file,"2026-11-02T"+["17:30","15:45","19:10"][i]);
 }
 bind("山里真安静，只听得见风声。","auto","2026-11-02T15:45",[lib.assets[1].id]);
 bind("夕阳落进山谷的时候，天边还亮着一抹橘色，转眼就看到了月亮。","manual","2026-11-02T19:15",[lib.assets[0].id,lib.assets[2].id]);
 await generate();say("示例已生成 · 使用合成图片和预设原话。可搜索“安静”，或新建库测试自己的素材。");
});
create("我的手记");
